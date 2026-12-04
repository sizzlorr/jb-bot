"""Tests for multi-source ingestion adapters and fault isolation."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
import respx

from job_blow_bot.config import JobSpyConfig
from job_blow_bot.models import CompanyTarget, RawJob
from job_blow_bot.sources.ats import enrich_greenhouse_description, fetch_all_ats, verify_ats_board
from job_blow_bot.sources.feeds import fetch_all_feeds
from job_blow_bot.sources.jobspy_adapter import (
    enrich_linkedin_description,
    fetch_jobspy_isolated,
)
from job_blow_bot.sources.jobspy_runner import (
    _extract_linkedin_detail_url,
    _parse_is_remote,
)


@pytest.mark.asyncio
async def test_ats_fetch_and_fault_isolation() -> None:
    companies = [
        CompanyTarget(provider="greenhouse", slug="acme"),
        CompanyTarget(provider="lever", slug="blocked-co"),
        CompanyTarget(provider="ashby", slug="ashby-co"),
        CompanyTarget(provider="workable", slug="workable-co"),
    ]
    with respx.mock(assert_all_mocked=True) as router:
        router.get("https://boards-api.greenhouse.io/v1/boards/acme/jobs").mock(
            return_value=httpx.Response(
                200,
                json={
                    "jobs": [
                        {
                            "id": 1,
                            "title": "Senior Python Engineer",
                            "absolute_url": "https://boards.greenhouse.io/acme/jobs/1",
                            "location": {"name": "Remote"},
                            "updated_at": "2026-12-01",
                        }
                    ]
                },
            )
        )
        router.get("https://api.lever.co/v0/postings/blocked-co?mode=json").mock(
            return_value=httpx.Response(429, text="Rate limited")
        )
        router.get("https://api.ashbyhq.com/posting-api/job-board/ashby-co").mock(
            return_value=httpx.Response(
                200,
                json={
                    "jobs": [
                        {
                            "title": "AI Engineer",
                            "jobUrl": "https://jobs.ashbyhq.com/ashby-co/2",
                            "location": "Anywhere",
                            "isRemote": True,
                            "descriptionPlain": "Remote B2B",
                        }
                    ]
                },
            )
        )
        router.get("https://apply.workable.com/api/v1/widget/accounts/workable-co").mock(
            return_value=httpx.Response(
                200,
                json={
                    "jobs": [
                        {
                            "title": "Backend Engineer",
                            "url": "https://apply.workable.com/workable-co/j/ABC",
                            "city": "Kyiv",
                            "country": "Ukraine",
                            "telecommuting": True,
                            "description": "Python backend",
                        }
                    ]
                },
            )
        )

        async with httpx.AsyncClient() as client:
            outcomes = await fetch_all_ats(client, companies, asyncio.Semaphore(5))

    by_source = {o.source: o for o in outcomes}
    assert by_source["greenhouse:acme"].ok
    assert len(by_source["greenhouse:acme"].jobs) == 1
    assert not by_source["lever:blocked-co"].ok
    assert "429" in (by_source["lever:blocked-co"].error or "")
    assert by_source["ashby:ashby-co"].ok
    assert by_source["ashby:ashby-co"].jobs[0].location == "Remote (Anywhere)"
    assert by_source["workable:workable-co"].ok
    assert "Remote" in by_source["workable:workable-co"].jobs[0].location


@pytest.mark.asyncio
async def test_verify_ats_board() -> None:
    with respx.mock(assert_all_mocked=True) as router:
        router.get("https://boards-api.greenhouse.io/v1/boards/validco/jobs").mock(
            return_value=httpx.Response(200, json={"jobs": []})
        )
        router.get("https://boards-api.greenhouse.io/v1/boards/missingco/jobs").mock(
            return_value=httpx.Response(404)
        )
        async with httpx.AsyncClient() as client:
            ok, msg = await verify_ats_board(client, "greenhouse", "validco")
            bad, err_msg = await verify_ats_board(client, "greenhouse", "missingco")
    assert ok and "0 active postings" in msg
    assert not bad and "404" in err_msg


@pytest.mark.asyncio
async def test_enrich_greenhouse_description() -> None:
    job = RawJob(
        source="greenhouse:acme",
        company="acme",
        title="Senior Python Engineer",
        apply_url="https://boards.greenhouse.io/acme/jobs/1",
        detail_url="https://boards-api.greenhouse.io/v1/boards/acme/jobs/1",
    )
    with respx.mock(assert_all_mocked=True) as router:
        router.get("https://boards-api.greenhouse.io/v1/boards/acme/jobs/1").mock(
            return_value=httpx.Response(
                200, json={"content": "<p>Worldwide remote &amp; B2B contractor friendly</p>"}
            )
        )
        async with httpx.AsyncClient() as client:
            await enrich_greenhouse_description(client, job, asyncio.Semaphore(2))
    assert job.description == "Worldwide remote & B2B contractor friendly"


@pytest.mark.asyncio
async def test_feeds_fetch_and_fault_isolation() -> None:
    wwr_rss = """<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel>
      <item>
        <title>CoolCo: Senior Backend Engineer</title>
        <link>https://weworkremotely.com/remote-jobs/coolco-backend</link>
        <region>Anywhere in the World</region>
        <description>Python and Postgres</description>
      </item>
    </channel></rss>"""

    with respx.mock(assert_all_mocked=True) as router:
        router.get("https://remoteok.com/api").mock(
            return_value=httpx.Response(
                200,
                json=[
                    {"legal": "notice"},
                    {
                        "company": "ROK Co",
                        "position": "Staff Python Engineer",
                        "url": "https://remoteok.com/l/123",
                        "location": "Worldwide",
                        "salary_min": 120000,
                        "salary_max": 160000,
                    },
                ],
            )
        )
        router.get("https://weworkremotely.com/categories/remote-programming-jobs.rss").mock(
            return_value=httpx.Response(200, text=wwr_rss)
        )
        router.get("https://weworkremotely.com/categories/remote-devops-sysadmin-jobs.rss").mock(
            return_value=httpx.Response(200, text=wwr_rss)
        )
        router.get("https://remotive.com/api/remote-jobs?category=software-dev").mock(
            return_value=httpx.Response(403, text="Cloudflare block")
        )
        router.get("https://himalayas.app/jobs/api?limit=50").mock(
            return_value=httpx.Response(
                200,
                json={
                    "jobs": [
                        {
                            "title": "LLM Engineer",
                            "companyName": "HimCo",
                            "applicationLink": "https://himalayas.app/jobs/himco/llm",
                            "locationRestrictions": [],
                            "minSalary": 100000,
                            "maxSalary": 140000,
                            "currency": "USD",
                        }
                    ]
                },
            )
        )

        async with httpx.AsyncClient() as client:
            outcomes = await fetch_all_feeds(
                client,
                {
                    "remoteok": True,
                    "weworkremotely": True,
                    "remotive": True,
                    "himalayas": True,
                },
                asyncio.Semaphore(5),
            )

    by_source = {o.source: o for o in outcomes}
    assert by_source["remoteok"].ok and len(by_source["remoteok"].jobs) == 1
    assert by_source["weworkremotely"].ok and len(by_source["weworkremotely"].jobs) == 1
    assert not by_source["remotive"].ok
    assert by_source["himalayas"].ok and len(by_source["himalayas"].jobs) == 1


@pytest.mark.asyncio
async def test_wwr_oversized_rss_is_isolated() -> None:
    huge_payload = "x" * (2 * 1024 * 1024 + 10)
    with respx.mock(assert_all_mocked=True) as router:
        router.get("https://weworkremotely.com/categories/remote-programming-jobs.rss").mock(
            return_value=httpx.Response(200, text=huge_payload)
        )
        router.get("https://remoteok.com/api").mock(
            return_value=httpx.Response(200, json=[{"legal": "notice"}])
        )
        async with httpx.AsyncClient() as client:
            outcomes = await fetch_all_feeds(
                client,
                {
                    "remoteok": True,
                    "weworkremotely": True,
                    "remotive": False,
                    "himalayas": False,
                },
                asyncio.Semaphore(2),
            )

    by_source = {o.source: o for o in outcomes}
    assert by_source["remoteok"].ok
    assert not by_source["weworkremotely"].ok
    assert "byte limit" in (by_source["weworkremotely"].error or "")


@pytest.mark.asyncio
async def test_greenhouse_non_numeric_job_id_rejected() -> None:
    with respx.mock(assert_all_mocked=True) as router:
        router.get("https://boards-api.greenhouse.io/v1/boards/acme/jobs").mock(
            return_value=httpx.Response(
                200,
                json={
                    "jobs": [
                        {
                            "id": "../admin",
                            "title": "TypeScript Engineer",
                            "absolute_url": "https://boards.greenhouse.io/acme/jobs/1",
                        }
                    ]
                },
            )
        )
        async with httpx.AsyncClient() as client:
            outcomes = await fetch_all_ats(
                client, [CompanyTarget(provider="greenhouse", slug="acme")], asyncio.Semaphore(1)
            )
    assert outcomes[0].ok
    assert outcomes[0].jobs[0].detail_url == ""


def test_jobspy_subprocess_env_strips_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    from job_blow_bot.sources.jobspy_adapter import _safe_subprocess_env

    monkeypatch.setenv("DATABASE_URL", "postgresql://secret:pw@host/db")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:ABCDEF_SECRET_TOKEN")
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaSySecretKey1234567890")
    monkeypatch.setenv("WORKER_TRIGGER_SECRET", "super-secret-hex")

    env = _safe_subprocess_env()
    assert "DATABASE_URL" not in env
    assert "TELEGRAM_BOT_TOKEN" not in env
    assert "GEMINI_API_KEY" not in env
    assert "WORKER_TRIGGER_SECRET" not in env


@pytest.mark.asyncio
async def test_jobspy_timeout_salvages_partial_jobs(monkeypatch: pytest.MonkeyPatch) -> None:
    stdout_reader = asyncio.StreamReader()
    stderr_reader = asyncio.StreamReader()

    job_line = json.dumps(
        {
            "source": "jobspy:linkedin",
            "company": "GlobalCo",
            "title": "Senior Angular Developer",
            "apply_url": "https://www.linkedin.com/jobs/view/4498508438/",
            "location": "",
            "description": "",
            "compensation": "",
            "posted_at": "2026-12-04",
            "detail_url": "https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/4498508438",
        }
    ).encode("utf-8") + b"\n"
    stdout_reader.feed_data(job_line)

    class _FakeStdin:
        def write(self, data: bytes) -> None:
            pass

        async def drain(self) -> None:
            pass

        def close(self) -> None:
            pass

    class _FakeProcess:
        def __init__(self) -> None:
            self.stdin = _FakeStdin()
            self.stdout = stdout_reader
            self.stderr = stderr_reader
            self.returncode: int | None = None
            self._done = asyncio.Event()
            self.killed = False

        def kill(self) -> None:
            self.killed = True
            self.returncode = -9
            stdout_reader.feed_eof()
            stderr_reader.feed_eof()
            self._done.set()

        async def wait(self) -> int:
            await self._done.wait()
            return self.returncode if self.returncode is not None else 0

    fake_proc = _FakeProcess()

    async def _fake_create_subprocess_exec(*args, **kwargs):
        return fake_proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _fake_create_subprocess_exec)

    cfg = JobSpyConfig(sites=["linkedin"], search_terms=["Angular Developer Worldwide"])
    outcome = await fetch_jobspy_isolated(cfg, timeout_seconds=0.05)

    assert fake_proc.killed is True
    assert outcome.ok is True
    assert len(outcome.jobs) == 1
    assert outcome.jobs[0].title == "Senior Angular Developer"
    assert outcome.jobs[0].company == "GlobalCo"
    assert outcome.jobs[0].detail_url == "https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/4498508438"


def test_jobspy_runner_remote_flag_and_linkedin_detail_url() -> None:
    assert _parse_is_remote(True) is True
    assert _parse_is_remote("true") is True
    assert _parse_is_remote(False) is False
    assert _parse_is_remote("False") is False
    assert _parse_is_remote(None) is None
    assert _parse_is_remote("nan") is None

    assert (
        _extract_linkedin_detail_url("linkedin", "https://www.linkedin.com/jobs/view/4498508438/")
        == "https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/4498508438"
    )
    assert (
        _extract_linkedin_detail_url(
            "linkedin", "https://www.linkedin.com/jobs/view/ai-automation-developer-4498508438?trk=abc"
        )
        == "https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/4498508438"
    )
    assert _extract_linkedin_detail_url("indeed", "https://www.linkedin.com/jobs/view/4498508438/") == ""


@pytest.mark.asyncio
async def test_enrich_linkedin_description_detects_onsite() -> None:
    guest_html = """
    <div class="top-card-layout__card">
      <span class="topcard__flavor topcard__flavor--bullet">Mumbai, Maharashtra, India</span>
      <span class="description__job-criteria-text">On-site</span>
    </div>
    <div class="show-more-less-html__markup">
      <p>AI Automation &amp; Workflow Developer using n8n and Make.com.</p>
    </div>
    """
    job = RawJob(
        source="jobspy:linkedin",
        company="Navguide Solutions LLP",
        title="AI Automation & Workflow Developer",
        apply_url="https://www.linkedin.com/jobs/view/4498508438/",
        location="",
        detail_url="https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/4498508438",
    )
    with respx.mock(assert_all_mocked=True) as router:
        router.get("https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/4498508438").mock(
            return_value=httpx.Response(200, text=guest_html)
        )
        async with httpx.AsyncClient() as client:
            await enrich_linkedin_description(client, job, asyncio.Semaphore(2))

    assert "n8n and Make.com" in job.description
    assert job.location == "On-site | Mumbai, Maharashtra, India"
