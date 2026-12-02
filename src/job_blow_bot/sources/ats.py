"""Direct public ATS board adapters (Greenhouse, Lever, Ashby, Workable)."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx

from job_blow_bot.models import CompanyTarget, RawJob, SourceOutcome
from job_blow_bot.pipeline.prefilter import clean_html
from job_blow_bot.sources.base import run_isolated


logger = logging.getLogger(__name__)


def _format_location(val: Any) -> str:
    if isinstance(val, dict):
        return str(val.get("name") or val.get("location") or "").strip()
    if isinstance(val, list):
        return ", ".join(str(x).strip() for x in val if x)
    return str(val or "").strip()


async def fetch_greenhouse(
    client: httpx.AsyncClient, slug: str, sem: asyncio.Semaphore
) -> list[RawJob]:
    """Fetch jobs from a public Greenhouse board API without heavy bulk content."""
    url = f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs"
    async with sem:
        resp = await client.get(url)
        resp.raise_for_status()
        payload = resp.json()
    del resp

    jobs: list[RawJob] = []
    for item in payload.get("jobs", []):
        apply_url = str(item.get("absolute_url") or "").strip()
        title = str(item.get("title") or "").strip()
        if not apply_url or not title:
            continue
        job_id = item.get("id")
        detail_url = (
            f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs/{job_id}"
            if job_id is not None and str(job_id).isdigit()
            else ""
        )
        jobs.append(
            RawJob(
                source=f"greenhouse:{slug}",
                company=slug,
                title=title,
                apply_url=apply_url,
                location=_format_location(item.get("location")),
                description=clean_html(str(item.get("content") or ""), max_chars=4000),
                posted_at=str(item.get("updated_at") or ""),
                detail_url=detail_url,
            )
        )
    del payload
    return jobs


async def enrich_greenhouse_description(
    client: httpx.AsyncClient,
    job: RawJob,
    sem: asyncio.Semaphore,
    max_chars: int = 4000,
) -> None:
    """Lazy-fetch description for a pre-filtered Greenhouse job before LLM triage."""
    if not job.detail_url or job.description:
        return
    try:
        async with sem:
            resp = await client.get(job.detail_url, timeout=15.0)
            resp.raise_for_status()
            data = resp.json()
        job.description = clean_html(str(data.get("content") or ""), max_chars=max_chars)
        del resp, data
    except Exception as exc:
        logger.warning(
            "Failed lazy detail fetch for '%s @ %s': %s",
            job.title,
            job.company,
            type(exc).__name__,
        )


async def fetch_lever(
    client: httpx.AsyncClient, slug: str, sem: asyncio.Semaphore
) -> list[RawJob]:
    """Fetch jobs from a public Lever postings API."""
    url = f"https://api.lever.co/v0/postings/{slug}?mode=json"
    async with sem:
        resp = await client.get(url)
        resp.raise_for_status()
        payload = resp.json()
    del resp

    if not isinstance(payload, list):
        return []

    jobs: list[RawJob] = []
    for item in payload:
        apply_url = str(item.get("hostedUrl") or item.get("applyUrl") or "").strip()
        title = str(item.get("text") or "").strip()
        if not apply_url or not title:
            continue
        cats = item.get("categories") or {}
        loc = _format_location(cats.get("location") or cats.get("allLocations") or "")
        desc = str(item.get("descriptionPlain") or item.get("description") or "")
        salary = item.get("salaryRange") or {}
        comp = ""
        if isinstance(salary, dict) and (salary.get("min") or salary.get("max")):
            comp = f"{salary.get('currency', '')} {salary.get('min', '')}-{salary.get('max', '')}".strip()
        jobs.append(
            RawJob(
                source=f"lever:{slug}",
                company=slug,
                title=title,
                apply_url=apply_url,
                location=loc,
                description=clean_html(desc, max_chars=4000),
                compensation=comp,
                posted_at=str(item.get("createdAt") or ""),
            )
        )
    return jobs


async def fetch_ashby(
    client: httpx.AsyncClient, slug: str, sem: asyncio.Semaphore
) -> list[RawJob]:
    """Fetch jobs from a public Ashby job board API."""
    url = f"https://api.ashbyhq.com/posting-api/job-board/{slug}"
    async with sem:
        resp = await client.get(url)
        resp.raise_for_status()
        payload = resp.json()
    del resp

    jobs: list[RawJob] = []
    for item in payload.get("jobs", []):
        apply_url = str(item.get("jobUrl") or item.get("applyUrl") or "").strip()
        title = str(item.get("title") or "").strip()
        if not apply_url or not title:
            continue
        loc = str(item.get("location") or "").strip()
        if item.get("isRemote") and "remote" not in loc.lower():
            loc = f"Remote ({loc})" if loc else "Remote"
        comp_obj = item.get("compensation") or {}
        comp = str(comp_obj.get("compensationTierSummary") or "").strip() if isinstance(comp_obj, dict) else ""
        jobs.append(
            RawJob(
                source=f"ashby:{slug}",
                company=slug,
                title=title,
                apply_url=apply_url,
                location=loc,
                description=clean_html(
                    str(item.get("descriptionHtml") or item.get("descriptionPlain") or ""),
                    max_chars=4000,
                ),
                compensation=comp,
                posted_at=str(item.get("publishedAt") or ""),
            )
        )
    return jobs


async def fetch_workable(
    client: httpx.AsyncClient, slug: str, sem: asyncio.Semaphore
) -> list[RawJob]:
    """Fetch jobs from a public Workable widget API."""
    url = f"https://apply.workable.com/api/v1/widget/accounts/{slug}"
    async with sem:
        resp = await client.get(url)
        resp.raise_for_status()
        payload = resp.json()
    del resp

    jobs: list[RawJob] = []
    for item in payload.get("jobs", []):
        apply_url = str(item.get("url") or item.get("application_url") or "").strip()
        title = str(item.get("title") or "").strip()
        if not apply_url or not title:
            continue
        loc_parts = [
            str(item.get("city") or "").strip(),
            str(item.get("country") or "").strip(),
        ]
        loc = ", ".join(p for p in loc_parts if p)
        if item.get("telecommuting") and "remote" not in loc.lower():
            loc = f"Remote ({loc})" if loc else "Remote"
        jobs.append(
            RawJob(
                source=f"workable:{slug}",
                company=slug,
                title=title,
                apply_url=apply_url,
                location=loc,
                description=clean_html(str(item.get("description") or ""), max_chars=4000),
                posted_at=str(item.get("published_on") or ""),
            )
        )
    return jobs


_ATS_FETCHERS = {
    "greenhouse": fetch_greenhouse,
    "lever": fetch_lever,
    "ashby": fetch_ashby,
    "workable": fetch_workable,
}


async def fetch_all_ats(
    client: httpx.AsyncClient,
    companies: list[CompanyTarget],
    sem: asyncio.Semaphore,
) -> list[SourceOutcome]:
    """Poll all configured ATS company boards in isolated error boundaries."""
    tasks = []
    for company in companies:
        fetcher = _ATS_FETCHERS.get(company.provider)
        if fetcher is None:
            continue
        source_name = f"{company.provider}:{company.slug}"
        tasks.append(run_isolated(source_name, fetcher(client, company.slug, sem)))
    if not tasks:
        return []
    return list(await asyncio.gather(*tasks))


async def verify_ats_board(
    client: httpx.AsyncClient, provider: str, slug: str
) -> tuple[bool, str]:
    """Verify a public ATS board slug exists and returns valid JSON."""
    fetcher = _ATS_FETCHERS.get(provider)
    if fetcher is None:
        return False, f"Unsupported provider '{provider}'."
    try:
        jobs = await fetcher(client, slug, asyncio.Semaphore(1))
        return True, f"Verified {provider}:{slug} ({len(jobs)} active postings)."
    except httpx.HTTPStatusError as exc:
        return False, f"ATS board returned HTTP {exc.response.status_code}."
    except Exception as exc:
        return False, f"Failed to verify board ({type(exc).__name__})."
