"""Single scan cycle orchestrator for job-worker."""

from __future__ import annotations

import asyncio
from collections import Counter
import gc
import logging
from dataclasses import dataclass

import httpx

from job_blow_bot.config import Settings, load_companies_config, load_profile_config
from job_blow_bot.db.pool import create_db_pool, ensure_schema
from job_blow_bot.db.repository import JobRepository
from job_blow_bot.llm.gemini import GeminiClient
from job_blow_bot.llm.triage import triage_jobs
from job_blow_bot.models import CompanyTarget, FunnelDelta, NotifiedJob, RawJob, ScrapeAuditEntry, SourceOutcome
from job_blow_bot.pipeline.dedup import deduplicate_batch
from job_blow_bot.pipeline.digest import send_digest_to_telegram, send_text_to_telegram
from job_blow_bot.pipeline.prefilter import (
    compute_priority_score,
    compute_remote_openness_score,
    is_company_target_muted,
    is_job_muted,
    normalize_mute_pattern,
    prefilter_job,
)
from job_blow_bot.sources.ats import enrich_greenhouse_description, fetch_all_ats
from job_blow_bot.sources.base import DEFAULT_HEADERS
from job_blow_bot.sources.feeds import fetch_all_feeds
from job_blow_bot.sources.jobspy_adapter import enrich_linkedin_description, fetch_jobspy_isolated

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class CycleReport:
    """Summary metrics from one worker execution cycle."""

    sources_ok: int
    sources_failed: int
    scraped: int
    batch_unique: int
    new_candidates: int
    pre_filtered_out: int
    triaged: int
    geo_rejected: int
    low_score: int
    notified: int
    quota_exhausted: bool = False


async def _collect_sources(
    settings: Settings,
    profile_feeds: dict[str, bool],
    companies: list[CompanyTarget],
    profile,
) -> tuple[list[SourceOutcome], list[RawJob]]:
    sem = asyncio.Semaphore(min(2, settings.http_max_concurrency))
    async with httpx.AsyncClient(headers=DEFAULT_HEADERS, timeout=20.0, follow_redirects=True) as client:
        ats_coro = fetch_all_ats(client, companies, sem)
        feeds_coro = fetch_all_feeds(client, profile_feeds, sem)
        if settings.jobspy_enabled:
            jobspy_coro = fetch_jobspy_isolated(
                profile.jobspy,
                timeout_seconds=settings.jobspy_timeout_seconds,
                proxies=settings.parsed_jobspy_proxies(),
            )
            ats_outcomes, feed_outcomes, jobspy_outcome = await asyncio.gather(
                ats_coro, feeds_coro, jobspy_coro
            )
            all_outcomes = [*ats_outcomes, *feed_outcomes, jobspy_outcome]
        else:
            ats_outcomes, feed_outcomes = await asyncio.gather(ats_coro, feeds_coro)
            all_outcomes = [*ats_outcomes, *feed_outcomes]

    all_jobs: list[RawJob] = []
    for outcome in all_outcomes:
        if outcome.ok:
            all_jobs.extend(outcome.jobs)
    return all_outcomes, all_jobs


_ATS_PREFIXES = ("greenhouse:", "lever:", "ashby:", "workable:")


def _log_prefilter_breakdown(reasons: Counter[str], dropped: int) -> None:
    if not reasons:
        return
    summary = ", ".join(f"{k}={v}" for k, v in reasons.most_common())
    logger.info("Pre-filter breakdown (%d dropped): %s", dropped, summary)


def _audit_entry(
    job: RawJob, outcome: str, reason: str, fit_score: int | None = None
) -> ScrapeAuditEntry:
    return ScrapeAuditEntry(
        source=job.source,
        company=job.company,
        title=job.title,
        location=job.location,
        apply_url=job.apply_url,
        outcome=outcome,
        fit_score=fit_score,
        reason=reason,
    )


async def run_scan_cycle(
    settings: Settings, dry_run: bool = False, notify_if_empty: bool = False
) -> CycleReport:
    """Execute one complete ingestion -> dedup -> prefilter -> triage -> digest -> cleanup cycle."""
    profile = load_profile_config(settings.profile_config_path)
    yaml_companies = load_companies_config(settings.companies_config_path)
    static_mutes = {
        m for raw in profile.filters.muted_companies if (m := normalize_mute_pattern(raw))
    }

    if dry_run:
        companies = [
            c
            for p, s in yaml_companies
            if not is_company_target_muted(
                c := CompanyTarget(provider=p, slug=s), static_mutes
            )
        ]
        outcomes, raw_jobs = await _collect_sources(settings, profile.feeds, companies, profile)
        scraped_count = len(raw_jobs)
        unique_jobs = deduplicate_batch(raw_jobs)
        del raw_jobs
        gc.collect()
        passed: list[RawJob] = []
        dry_reasons: Counter[str] = Counter()
        for j in unique_jobs:
            if is_job_muted(j, static_mutes):
                continue
            ok, reason = prefilter_job(j, profile)
            if ok:
                passed.append(j)
            else:
                dry_reasons[reason.split(":", 1)[0]] += 1
        passed.sort(
            key=lambda j: (
                -compute_priority_score(j, profile),
                -compute_remote_openness_score(j),
                0 if j.source.startswith(_ATS_PREFIXES) else 1,
            )
        )
        dropped_count = len(unique_jobs) - len(passed)
        report = CycleReport(
            sources_ok=sum(1 for o in outcomes if o.ok),
            sources_failed=sum(1 for o in outcomes if not o.ok),
            scraped=scraped_count,
            batch_unique=len(unique_jobs),
            new_candidates=len(unique_jobs),
            pre_filtered_out=dropped_count,
            triaged=0,
            geo_rejected=0,
            low_score=0,
            notified=0,
        )
        _log_prefilter_breakdown(dry_reasons, dropped_count)
        for j in passed[:15]:
            logger.info(
                "Dry-run pass [prio=%d open=%d] %s @ %s (%s, loc=%r)",
                compute_priority_score(j, profile),
                compute_remote_openness_score(j),
                j.title,
                j.company,
                j.source,
                j.location,
            )
        logger.info(
            "Dry-run complete: sources ok=%d failed=%d | scraped=%d unique=%d passed_prefilter=%d filtered_out=%d",
            report.sources_ok,
            report.sources_failed,
            report.scraped,
            report.batch_unique,
            len(passed),
            report.pre_filtered_out,
        )
        return report

    settings.require_worker_secrets()

    # Step 1: Briefly open Neon pool to sync/fetch ATS company targets and active mutes, then close during slow scraping.
    pool = await create_db_pool(settings.database_url, min_size=0, max_size=3, connect_timeout=15.0)
    try:
        await ensure_schema(pool)
        repo = JobRepository(pool)
        await repo.sync_companies_from_config(yaml_companies)
        all_companies = await repo.list_companies(enabled_only=True)
        db_mutes = await repo.list_active_mutes()
    finally:
        await pool.close()

    muted_patterns = static_mutes | {
        m for row in db_mutes if (m := normalize_mute_pattern(str(row["pattern"])))
    }
    companies = [c for c in all_companies if not is_company_target_muted(c, muted_patterns)]
    if len(companies) < len(all_companies):
        logger.info(
            "Skipped %d muted ATS company board(s) before scraping.",
            len(all_companies) - len(companies),
        )

    # Step 2: Scrape all sources in parallel (isolated error boundaries).
    outcomes, raw_jobs = await _collect_sources(settings, profile.feeds, companies, profile)
    sources_ok = sum(1 for o in outcomes if o.ok)
    sources_failed = sum(1 for o in outcomes if not o.ok)
    scraped_count = len(raw_jobs)
    unique_jobs = deduplicate_batch(raw_jobs)
    batch_unique_count = len(unique_jobs)
    del raw_jobs, outcomes
    gc.collect()

    # Step 3: Filter out already-seen hashes using a quick Neon lookup, then release pool during LLM calls.
    pool = await create_db_pool(settings.database_url, min_size=0, max_size=3, connect_timeout=15.0)
    try:
        repo = JobRepository(pool)
        existing_dedup, existing_url = await repo.get_existing_hashes(
            [j.dedup_hash for j in unique_jobs],
            [j.url_hash for j in unique_jobs],
        )
    finally:
        await pool.close()

    new_jobs = [
        j for j in unique_jobs
        if j.dedup_hash not in existing_dedup and j.url_hash not in existing_url
    ]
    del unique_jobs
    gc.collect()

    # Step 4: Drop muted companies/domains (without marking seen so /unmute restores them) and pre-filter.
    passed_jobs: list[RawJob] = []
    seen_entries: list[tuple[str, str, str, str]] = []
    audit_entries: list[ScrapeAuditEntry] = []
    prefilter_reasons: Counter[str] = Counter()
    pre_filtered_out = 0
    muted_skipped = 0
    for job in new_jobs:
        if is_job_muted(job, muted_patterns):
            muted_skipped += 1
            continue
        ok, reason = prefilter_job(job, profile)
        if ok:
            passed_jobs.append(job)
        else:
            pre_filtered_out += 1
            prefilter_reasons[reason.split(":", 1)[0]] += 1
            seen_entries.append((job.dedup_hash, job.url_hash, job.source, "pre_filtered"))
            audit_entries.append(_audit_entry(job, "pre_filtered", reason))
    if muted_skipped:
        logger.info("Filtered out %d job(s) matching muted companies/domains.", muted_skipped)
    _log_prefilter_breakdown(prefilter_reasons, pre_filtered_out)

    # Prioritize priority_keywords (Angular, UI/UX Developer, hands-on n8n) first, then direct ATS boards,
    # and cap per-cycle Gemini evaluations to protect free-tier RPD.
    passed_jobs.sort(
        key=lambda j: (
            -compute_priority_score(j, profile),
            -compute_remote_openness_score(j),
            0 if j.source.startswith(_ATS_PREFIXES) else 1,
        )
    )
    triage_cap = profile.triage.max_triage_per_cycle
    deferred_count = max(0, len(passed_jobs) - triage_cap)
    if len(passed_jobs) > triage_cap:
        logger.info(
            "Capping Gemini triage this cycle to %d/%d candidates (remainder deferred to next cycle).",
            triage_cap,
            len(passed_jobs),
        )
        triage_batch = passed_jobs[:triage_cap]
    else:
        triage_batch = passed_jobs
    del passed_jobs
    gc.collect()

    # Lazy-fetch descriptions for Greenhouse and LinkedIn candidates that passed cheap title filtering,
    # then re-run deterministic geo/keyword pre-filter before touching Gemini.
    needs_detail = [j for j in triage_batch if j.detail_url and not j.description]
    if needs_detail:
        detail_sem = asyncio.Semaphore(settings.http_max_concurrency)
        async with httpx.AsyncClient(headers=DEFAULT_HEADERS, timeout=20.0, follow_redirects=True) as detail_http:
            await asyncio.gather(
                *(
                    enrich_linkedin_description(
                        detail_http,
                        job,
                        detail_sem,
                        max_chars=profile.triage.max_description_chars,
                    )
                    if job.detail_url.startswith("https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/")
                    else enrich_greenhouse_description(
                        detail_http,
                        job,
                        detail_sem,
                        max_chars=profile.triage.max_description_chars,
                    )
                    for job in needs_detail
                )
            )
        refined_batch: list[RawJob] = []
        enriched_reasons: Counter[str] = Counter()
        enriched_dropped = 0
        for job in triage_batch:
            ok, reason = prefilter_job(job, profile)
            if ok:
                refined_batch.append(job)
            else:
                pre_filtered_out += 1
                enriched_dropped += 1
                enriched_reasons[reason.split(":", 1)[0]] += 1
                seen_entries.append((job.dedup_hash, job.url_hash, job.source, "pre_filtered"))
                audit_entries.append(_audit_entry(job, "pre_filtered", reason))
        _log_prefilter_breakdown(enriched_reasons, enriched_dropped)
        triage_batch = refined_batch

    # Step 5: Tier-1 Gemini triage in memory (with RPM limiter & daily quota breaker).
    async with httpx.AsyncClient(timeout=60.0) as llm_http:
        gemini = GeminiClient(
            llm_http,
            api_key=settings.gemini_api_key,
            rpm_limit=settings.llm_rpm_limit,
            max_concurrency=settings.llm_max_concurrency,
        )
        triaged_pairs, quota_exhausted = await triage_jobs(
            triage_batch, gemini, settings.llm_triage_model, profile
        )

    geo_rejected = 0
    low_score = 0
    qualified: list[NotifiedJob] = []
    for job, result in triaged_pairs:
        if not result.geo_eligible:
            geo_rejected += 1
            reason = result.geo_reason or "geo_rejected"
            seen_entries.append((job.dedup_hash, job.url_hash, job.source, "geo_rejected"))
            audit_entries.append(_audit_entry(job, "geo_rejected", reason, fit_score=result.fit_score))
            logger.info(
                "Triage [geo_rejected %d/10] %s @ %s (%s, loc=%r) | %s",
                result.fit_score,
                job.title,
                job.company,
                job.source,
                job.location,
                reason,
            )
            continue
        if result.fit_score < profile.triage.min_fit_score:
            low_score += 1
            reason = (
                f"{result.summary} | geo: {result.geo_reason}".strip(" |")
                if result.summary
                else result.geo_reason
            )
            seen_entries.append((job.dedup_hash, job.url_hash, job.source, "low_score"))
            audit_entries.append(_audit_entry(job, "low_score", reason, fit_score=result.fit_score))
            logger.info(
                "Triage [low_score %d/10] %s @ %s (%s, loc=%r) | %s",
                result.fit_score,
                job.title,
                job.company,
                job.source,
                job.location,
                reason,
            )
            continue

        qual_reason = result.geo_reason or result.summary
        seen_entries.append((job.dedup_hash, job.url_hash, job.source, "qualified"))
        audit_entries.append(_audit_entry(job, "qualified", qual_reason, fit_score=result.fit_score))
        logger.info(
            "Triage [qualified %d/10] %s @ %s (%s, loc=%r) | %s",
            result.fit_score,
            job.title,
            job.company,
            job.source,
            job.location,
            qual_reason,
        )
        qualified.append(
            NotifiedJob(
                dedup_hash=job.dedup_hash,
                source=job.source,
                company=job.company,
                title=job.title,
                apply_url=job.apply_url,
                fit_score=result.fit_score,
                geo_note=result.geo_reason,
                compensation=result.compensation or job.compensation,
                tech_stack=result.tech_stack,
                summary=result.summary,
                red_flags=result.red_flags,
            )
        )

    qualified.sort(key=lambda j: j.fit_score, reverse=True)

    # Step 6: Persist seen_jobs & all qualified jobs as queued, deliver top pending digest, and clean expired rows.
    notified_count = 0
    pool = await create_db_pool(settings.database_url, min_size=0, max_size=3, connect_timeout=15.0)
    try:
        repo = JobRepository(pool)
        await repo.record_seen_jobs(seen_entries)
        await repo.record_scrape_audit(audit_entries)
        await repo.upsert_queued_jobs(qualified)
        pending_digest = await repo.get_queued_jobs(limit=profile.triage.max_alerts_per_digest)

        if pending_digest:
            tg_transport = httpx.AsyncHTTPTransport(local_address="0.0.0.0", retries=2)
            async with httpx.AsyncClient(transport=tg_transport, timeout=20.0) as tg_client:
                delivered = await send_digest_to_telegram(
                    tg_client,
                    settings.telegram_bot_token,
                    settings.allowed_telegram_user_id,
                    pending_digest,
                    window_label=f"{settings.scan_interval_minutes}m"
                    if settings.scan_interval_minutes != 60
                    else "1h",
                )
            for job_ids, msg_id in delivered:
                await repo.mark_jobs_notified(job_ids, msg_id)
                notified_count += len(job_ids)
        elif notify_if_empty:
            tg_transport = httpx.AsyncHTTPTransport(local_address="0.0.0.0", retries=2)
            summary_msg = (
                f"✅ Scan complete: {sources_ok}/{sources_ok + sources_failed} sources · "
                f"{len(triaged_pairs)} triaged · {geo_rejected} geo-rejected · "
                f"{low_score} low-score · 0 new remote/contractor-eligible matches."
            )
            if deferred_count > 0:
                summary_msg += f" ({deferred_count} remaining queued for next cycle.)"
            if quota_exhausted:
                summary_msg += " ⚠️ Gemini daily quota reached."
            async with httpx.AsyncClient(transport=tg_transport, timeout=20.0) as tg_client:
                await send_text_to_telegram(
                    tg_client,
                    settings.telegram_bot_token,
                    settings.allowed_telegram_user_id,
                    summary_msg,
                )

        await repo.increment_funnel_stats(
            FunnelDelta(
                scraped=pre_filtered_out + len(triaged_pairs),
                pre_filtered=pre_filtered_out,
                geo_rejected=geo_rejected,
                low_score=low_score,
                notified=notified_count,
            )
        )
        cleanup = await repo.cleanup_expired_records(
            notified_retention_hours=settings.notified_retention_hours,
            seen_retention_days=settings.seen_retention_days,
            audit_retention_hours=settings.audit_retention_hours,
        )
        logger.info(
            "Cycle complete: sources=%d/%d | new=%d pre_filtered=%d triaged=%d geo_rej=%d low=%d notified=%d | pruned_jobs=%d pruned_seen=%d",
            sources_ok,
            sources_ok + sources_failed,
            len(new_jobs),
            pre_filtered_out,
            len(triaged_pairs),
            geo_rejected,
            low_score,
            notified_count,
            cleanup["jobs_deleted"],
            cleanup["seen_deleted"],
        )
    finally:
        await pool.close()

    return CycleReport(
        sources_ok=sources_ok,
        sources_failed=sources_failed,
        scraped=scraped_count,
        batch_unique=batch_unique_count,
        new_candidates=len(new_jobs),
        pre_filtered_out=pre_filtered_out,
        triaged=len(triaged_pairs),
        geo_rejected=geo_rejected,
        low_score=low_score,
        notified=notified_count,
        quota_exhausted=quota_exhausted,
    )
