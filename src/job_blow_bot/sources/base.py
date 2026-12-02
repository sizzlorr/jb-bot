"""Shared source utilities and fault-isolation error boundaries."""

from __future__ import annotations

import gc
import logging
from collections.abc import Coroutine
from typing import Any

from job_blow_bot.models import RawJob, SourceOutcome

logger = logging.getLogger(__name__)

DEFAULT_HEADERS = {
    "User-Agent": "JobBlowBot/0.1 (+https://github.com/remote-job-copilot; async httpx)",
    "Accept": "application/json, application/xml, text/xml;q=0.9, */*;q=0.8",
}


async def run_isolated(
    source_name: str,
    coro: Coroutine[Any, Any, list[RawJob]],
) -> SourceOutcome:
    """Execute one ingestion adapter inside a fault-isolated boundary."""
    try:
        jobs = await coro
        if len(jobs) > 100:
            gc.collect()
        return SourceOutcome(source=source_name, jobs=jobs)
    except Exception as exc:
        logger.warning("Source '%s' failed (%s): %s", source_name, type(exc).__name__, exc)
        return SourceOutcome(source=source_name, jobs=[], error=f"{type(exc).__name__}: {exc}")
