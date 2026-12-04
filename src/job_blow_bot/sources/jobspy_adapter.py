"""Subprocess manager for isolated python-jobspy execution."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import sys

from job_blow_bot.config import JobSpyConfig
from job_blow_bot.models import RawJob, SourceOutcome
from job_blow_bot.pipeline.prefilter import clean_html

logger = logging.getLogger(__name__)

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
        )
    except Exception:
        return None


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
