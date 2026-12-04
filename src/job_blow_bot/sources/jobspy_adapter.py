"""Subprocess manager for isolated python-jobspy execution."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import sys

import httpx

from job_blow_bot.config import JobSpyConfig
from job_blow_bot.models import RawJob, SourceOutcome
from job_blow_bot.pipeline.prefilter import clean_html

logger = logging.getLogger(__name__)

_LINKEDIN_GUEST_PREFIX = "https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/"
_LI_LOC_RE = re.compile(
    r'<span[^>]*class="[^"]*topcard__flavor--bullet[^"]*"[^>]*>(.*?)</span>',
    re.IGNORECASE | re.DOTALL,
)
_LI_DESC_RE = re.compile(
    r'<div[^>]*class="[^"]*show-more-less-html__markup[^"]*"[^>]*>(.*?)</div>',
    re.IGNORECASE | re.DOTALL,
)
_LI_WORKPLACE_RE = re.compile(
    r'<span[^>]*class="[^"]*workplace[^"]*"[^>]*>(.*?)</span>',
    re.IGNORECASE | re.DOTALL,
)
_LI_ONSITE_RE = re.compile(r"\b(?:on-?site|in-?office)\b", re.IGNORECASE)
_LI_HYBRID_RE = re.compile(r"\bhybrid\b", re.IGNORECASE)

_SAFE_SUBPROCESS_ENV_KEYS = (
    "PATH",
    "HOME",
    "LANG",
    "LC_ALL",
    "TMPDIR",
    "SSL_CERT_FILE",
    "REQUESTS_CA_BUNDLE",
    "PYTHONUNBUFFERED",
)


def _safe_subprocess_env() -> dict[str, str]:
    """Return a minimal environment without leaking application secrets to child processes."""
    return {k: os.environ[k] for k in _SAFE_SUBPROCESS_ENV_KEYS if k in os.environ}


def _parse_jobspy_line(line: str) -> RawJob | None:
    """Parse a single JSONL line emitted by jobspy_runner into a RawJob."""
    stripped = line.strip()
    if not stripped:
        return None
    try:
        item = json.loads(stripped)
        return RawJob(
            source=item["source"],
            company=item["company"],
            title=item["title"],
            apply_url=item["apply_url"],
            location=item.get("location", ""),
            description=clean_html(item.get("description", ""), max_chars=4000),
            compensation=item.get("compensation", ""),
            posted_at=item.get("posted_at", ""),
            detail_url=item.get("detail_url", ""),
        )
    except Exception:
        return None


def parse_linkedin_guest_html(
    raw_html: str, max_chars: int = 4000
) -> tuple[str, str, str]:
    """Extract (description, location, workplace) from LinkedIn guest jobPosting HTML."""
    loc_match = _LI_LOC_RE.search(raw_html)
    location = clean_html(loc_match.group(1), max_chars=120) if loc_match else ""

    desc_match = _LI_DESC_RE.search(raw_html)
    description = (
        clean_html(desc_match.group(1), max_chars=max_chars) if desc_match else ""
    )

    workplace = ""
    wp_match = _LI_WORKPLACE_RE.search(raw_html)
    if wp_match:
        wp_text = clean_html(wp_match.group(1), max_chars=60).lower()
        if _LI_ONSITE_RE.search(wp_text) and "remote" not in wp_text:
            workplace = "On-site"
        elif _LI_HYBRID_RE.search(wp_text) and "remote" not in wp_text:
            workplace = "Hybrid"
        elif "remote" in wp_text:
            workplace = "Remote"
    elif desc_match:
        header_text = clean_html(raw_html[: desc_match.start()], max_chars=800).lower()
        if _LI_ONSITE_RE.search(header_text) and "remote" not in header_text:
            workplace = "On-site"
        elif _LI_HYBRID_RE.search(header_text) and "remote" not in header_text:
            workplace = "Hybrid"

    return description, location, workplace


async def enrich_linkedin_description(
    client: httpx.AsyncClient,
    job: RawJob,
    sem: asyncio.Semaphore,
    max_chars: int = 4000,
) -> None:
    """Lazy-fetch description and workplace type for a pre-filtered LinkedIn job."""
    if not job.detail_url.startswith(_LINKEDIN_GUEST_PREFIX) or job.description:
        return
    try:
        async with sem:
            resp = await client.get(job.detail_url, timeout=15.0)
            resp.raise_for_status()
            html_body = resp.text[: 512 * 1024]
        desc, real_loc, workplace = parse_linkedin_guest_html(
            html_body, max_chars=max_chars
        )
        if desc:
            job.description = desc
        if real_loc and (not job.location or job.location.strip().lower() == "remote"):
            if workplace == "Remote" and "remote" not in real_loc.lower():
                job.location = f"Remote ({real_loc})"
            else:
                job.location = real_loc
        if workplace in ("On-site", "Hybrid") and workplace.lower() not in job.location.lower():
            job.location = f"{workplace} | {job.location}".strip(" |")
    except Exception as exc:
        logger.warning(
            "Failed lazy LinkedIn detail fetch for '%s @ %s': %s",
            job.title,
            job.company,
            type(exc).__name__,
        )


async def fetch_jobspy_isolated(
    cfg: JobSpyConfig,
    timeout_seconds: int = 180,
    proxies: list[str] | None = None,
) -> SourceOutcome:
    """Run python-jobspy in a bounded subprocess and release its RAM immediately."""
    if not cfg.sites or not cfg.search_terms:
        return SourceOutcome(source="jobspy", jobs=[])

    payload = {
        "sites": cfg.sites,
        "search_terms": cfg.search_terms,
        "regions": [r.model_dump() for r in cfg.regions],
        "results_wanted": cfg.results_wanted,
        "hours_old": cfg.hours_old,
        "proxies": proxies or None,
    }

    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "job_blow_bot.sources.jobspy_runner",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=_safe_subprocess_env(),
    )

    jobs: list[RawJob] = []
    stderr_lines: list[str] = []

    async def _read_stdout() -> None:
        if proc.stdout is None:
            return
        while line := await proc.stdout.readline():
            job = _parse_jobspy_line(line.decode("utf-8", errors="replace"))
            if job is not None:
                jobs.append(job)

    async def _read_stderr() -> None:
        if proc.stderr is None:
            return
        while line := await proc.stderr.readline():
            text = line.decode("utf-8", errors="replace").strip()
            if text:
                stderr_lines.append(text)

    stdout_task = asyncio.create_task(_read_stdout())
    stderr_task = asyncio.create_task(_read_stderr())

    try:
        if proc.stdin is not None:
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                proc.stdin.write(json.dumps(payload).encode("utf-8"))
                await proc.stdin.drain()
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                proc.stdin.close()

        await asyncio.wait_for(
            asyncio.gather(stdout_task, stderr_task, proc.wait()),
            timeout=timeout_seconds,
        )
    except asyncio.TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        await proc.wait()
        for task in (stdout_task, stderr_task):
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        for line in stderr_lines:
            logger.warning("%s", line)
        if jobs:
            logger.warning(
                "JobSpy subprocess timed out after %ds; salvaged %d partial job(s).",
                timeout_seconds,
                len(jobs),
            )
            return SourceOutcome(source="jobspy", jobs=jobs)
        msg = f"JobSpy subprocess timed out after {timeout_seconds}s"
        logger.warning(msg)
        return SourceOutcome(source="jobspy", jobs=[], error=msg)
    except Exception as exc:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        await proc.wait()
        for task in (stdout_task, stderr_task):
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        logger.warning("JobSpy subprocess error: %s", exc)
        return SourceOutcome(source="jobspy", jobs=[], error=str(exc))

    for line in stderr_lines:
        logger.warning("%s", line)

    if proc.returncode != 0 and not jobs:
        return SourceOutcome(
            source="jobspy",
            jobs=[],
            error=f"JobSpy exited with code {proc.returncode}",
        )
    return SourceOutcome(source="jobspy", jobs=jobs)
