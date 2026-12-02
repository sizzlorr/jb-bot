"""Tier-1 Gemini triage batch runner with quota circuit-breaking."""

from __future__ import annotations

import asyncio
import logging

from job_blow_bot.config import ProfileConfig
from job_blow_bot.llm.gemini import (
    DailyQuotaExhaustedError,
    GeminiClient,
    GeminiError,
    ModelNotFoundError,
)
from job_blow_bot.llm.prompts import TRIAGE_RESPONSE_SCHEMA, build_triage_prompt
from job_blow_bot.models import RawJob, TriageResult
from job_blow_bot.pipeline.prefilter import clean_html

logger = logging.getLogger(__name__)


def _parse_triage_result(data: dict) -> TriageResult:
    raw_score = int(data.get("fit_score", 1))
    clamped_score = max(1, min(10, raw_score))
    stack = [str(x).strip() for x in (data.get("tech_stack") or []) if str(x).strip()][:8]
    flags = [str(x).strip() for x in (data.get("red_flags") or []) if str(x).strip()][:5]
    return TriageResult(
        geo_eligible=bool(data.get("geo_eligible", False)),
        geo_reason=str(data.get("geo_reason") or "").strip()[:240],
        fit_score=clamped_score,
        compensation=str(data.get("compensation") or "Not specified").strip()[:120],
        tech_stack=stack,
        summary=str(data.get("summary") or "").strip()[:400],
        red_flags=flags,
    )


async def triage_jobs(
    jobs: list[RawJob],
    gemini: GeminiClient,
    model: str,
    profile: ProfileConfig,
) -> tuple[list[tuple[RawJob, TriageResult]], bool]:
    """Evaluate pre-filtered jobs with Gemini Tier-1 model.

    Returns (evaluated_pairs, quota_exhausted). If daily RPD quota is hit,
    remaining untriaged jobs are skipped cleanly so they can be retried next cycle.
    """
    if not jobs:
        return [], False

    stop_event = asyncio.Event()
    results: list[tuple[RawJob, TriageResult]] = []
    completed = 0

    async def _eval_one(job: RawJob) -> tuple[RawJob, TriageResult] | None:
        nonlocal completed
        if stop_event.is_set():
            return None
        cleaned = clean_html(job.description, max_chars=profile.triage.max_description_chars)
        system, user = build_triage_prompt(job, cleaned, profile)
        try:
            payload = await gemini.generate_json(
                model=model,
                system_instruction=system,
                user_content=user,
                response_schema=TRIAGE_RESPONSE_SCHEMA,
            )
            completed += 1
            if completed % 10 == 0 or completed == len(jobs):
                logger.info("Gemini triage progress: %d/%d", completed, len(jobs))
            return job, _parse_triage_result(payload)
        except (DailyQuotaExhaustedError, ModelNotFoundError) as exc:
            if not stop_event.is_set():
                logger.error("Stopping triage batch early: %s", exc)
            stop_event.set()
            return None
        except (GeminiError, ValueError, KeyError) as exc:
            logger.warning("Triage skipped for '%s @ %s': %s", job.title, job.company, exc)
            return None

    outcomes = await asyncio.gather(*(_eval_one(j) for j in jobs))
    for item in outcomes:
        if item is not None:
            results.append(item)

    if stop_event.is_set():
        logger.warning(
            "Gemini daily quota exhausted after %d/%d evaluations; leaving remaining jobs untriaged.",
            len(results),
            len(jobs),
        )
    return results, stop_event.is_set()
