"""Subprocess manager for isolated python-jobspy execution."""

from __future__ import annotations

import asyncio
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


async def fetch_jobspy_isolated(
    cfg: JobSpyConfig,
    timeout_seconds: int = 120,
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

    try:
        stdout_bytes, stderr_bytes = await asyncio.wait_for(
            proc.communicate(input=json.dumps(payload).encode("utf-8")),
            timeout=timeout_seconds,
        )
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        msg = f"JobSpy subprocess timed out after {timeout_seconds}s"
        logger.warning(msg)
        return SourceOutcome(source="jobspy", jobs=[], error=msg)
    except Exception as exc:
        proc.kill()
        await proc.wait()
        logger.warning("JobSpy subprocess error: %s", exc)
        return SourceOutcome(source="jobspy", jobs=[], error=str(exc))

    if stderr_bytes:
        for line in stderr_bytes.decode("utf-8", errors="replace").splitlines():
            if line.strip():
                logger.warning("%s", line.strip())

    jobs: list[RawJob] = []
    for line in stdout_bytes.decode("utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            item = json.loads(line)
            jobs.append(
                RawJob(
                    source=item["source"],
                    company=item["company"],
                    title=item["title"],
                    apply_url=item["apply_url"],
                    location=item.get("location", ""),
                    description=clean_html(item.get("description", ""), max_chars=4000),
                    compensation=item.get("compensation", ""),
                    posted_at=item.get("posted_at", ""),
                )
            )
        except Exception:
            continue

    if proc.returncode != 0 and not jobs:
        return SourceOutcome(
            source="jobspy",
            jobs=[],
            error=f"JobSpy exited with code {proc.returncode}",
        )
    return SourceOutcome(source="jobspy", jobs=jobs)
