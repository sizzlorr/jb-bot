"""Strictly parameterized PostgreSQL repository operations."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

import asyncpg

from job_blow_bot.models import CompanyTarget, FunnelDelta, NotifiedJob, ScrapeAuditEntry


def _row_to_job(row: asyncpg.Record) -> NotifiedJob:
    """Convert an asyncpg Record from `jobs` into a NotifiedJob model."""
    return NotifiedJob(
        id=row["id"],
        dedup_hash=row["dedup_hash"],
        source=row["source"],
        company=row["company"],
        title=row["title"],
        apply_url=row["apply_url"],
        fit_score=row["fit_score"],
        geo_note=row["geo_note"],
        compensation=row["compensation"],
        tech_stack=list(row["tech_stack"] or ()),
        summary=row["summary"],
        red_flags=list(row["red_flags"] or ()),
        status=row["status"],
        telegram_message_id=row["telegram_message_id"],
        created_at=row["created_at"],
        notified_at=row["notified_at"],
    )


class JobRepository:
    """Async repository encapsulating all Neon database reads and writes."""

    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    async def sync_companies_from_config(self, companies: list[tuple[str, str]]) -> int:
        """Seed target ATS companies from config/companies.yaml idempotently."""
        if not companies:
            return 0
        async with self._pool.acquire() as conn:
            result = await conn.executemany(
                """
                INSERT INTO ats_companies (provider, slug, display_name, enabled, added_via)
                VALUES ($1, $2, $2, true, 'config')
                ON CONFLICT (provider, slug) DO NOTHING
                """,
                companies,
            )
            _ = result
        return len(companies)

    async def list_companies(self, enabled_only: bool = True) -> list[CompanyTarget]:
        """Return tracked ATS companies sorted by provider and slug."""
        async with self._pool.acquire() as conn:
            if enabled_only:
                rows = await conn.fetch(
                    """
                    SELECT provider, slug, display_name, enabled, added_via
                    FROM ats_companies
                    WHERE enabled = true
                    ORDER BY provider, slug
                    """
                )
            else:
                rows = await conn.fetch(
                    """
                    SELECT provider, slug, display_name, enabled, added_via
                    FROM ats_companies
                    ORDER BY provider, slug
                    """
                )
        return [
            CompanyTarget(
                provider=r["provider"],
                slug=r["slug"],
                display_name=r["display_name"],
                enabled=r["enabled"],
                added_via=r["added_via"],
            )
            for r in rows
        ]

    async def add_company(
        self,
        provider: str,
        slug: str,
        display_name: str = "",
        added_via: str = "telegram",
    ) -> bool:
        """Insert or re-enable a target ATS company board."""
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                INSERT INTO ats_companies (provider, slug, display_name, enabled, added_via)
                VALUES ($1, $2, $3, true, $4)
                ON CONFLICT (provider, slug) DO UPDATE
                    SET enabled = true,
                        display_name = CASE
                            WHEN EXCLUDED.display_name <> '' THEN EXCLUDED.display_name
                            ELSE ats_companies.display_name
                        END
                RETURNING (xmax = 0) AS inserted
                """,
                provider,
                slug,
                display_name or slug,
                added_via,
            )
        return bool(row and row["inserted"])

    async def disable_company(self, provider: str, slug: str) -> bool:
        """Disable a tracked ATS company board."""
        async with self._pool.acquire() as conn:
            status = await conn.execute(
                """
                UPDATE ats_companies
                SET enabled = false
                WHERE provider = $1 AND slug = $2 AND enabled = true
                """,
                provider,
                slug,
            )
        return status.endswith("1")

    async def get_existing_hashes(
        self, dedup_hashes: list[str], url_hashes: list[str]
    ) -> tuple[set[str], set[str]]:
        """Look up already-seen dedup and URL hashes in a single round-trip."""
        if not dedup_hashes and not url_hashes:
            return set(), set()
        async with self._pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT dedup_hash, url_hash
                FROM seen_jobs
                WHERE dedup_hash = ANY($1::text[])
                   OR url_hash = ANY($2::text[])
                """,
                dedup_hashes,
                url_hashes,
            )
        return (
            {r["dedup_hash"] for r in rows},
            {r["url_hash"] for r in rows},
        )

    async def record_seen_jobs(self, entries: list[tuple[str, str, str, str]]) -> int:
        """Persist seen_jobs (dedup_hash, url_hash, source, outcome) idempotently."""
        if not entries:
            return 0
        async with self._pool.acquire() as conn:
            await conn.executemany(
                """
                INSERT INTO seen_jobs (dedup_hash, url_hash, source, outcome)
                VALUES ($1, $2, $3, $4)
                ON CONFLICT DO NOTHING
                """,
                entries,
            )
        return len(entries)

    async def upsert_queued_jobs(self, jobs: list[NotifiedJob]) -> list[NotifiedJob]:
        """Insert high-fit jobs awaiting digest notification; skip duplicates."""
        if not jobs:
            return []
        inserted: list[NotifiedJob] = []
        async with self._pool.acquire() as conn:
            async with conn.transaction():
                for job in jobs:
                    row = await conn.fetchrow(
                        """
                        INSERT INTO jobs (
                            id, dedup_hash, source, company, title, apply_url,
                            fit_score, geo_note, compensation, tech_stack, summary,
                            red_flags, status
                        )
                        VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, 'queued')
                        ON CONFLICT (dedup_hash) DO NOTHING
                        RETURNING *
                        """,
                        job.id,
                        job.dedup_hash,
                        job.source,
                        job.company,
                        job.title,
                        job.apply_url,
                        job.fit_score,
                        job.geo_note,
                        job.compensation,
                        job.tech_stack,
                        job.summary,
                        job.red_flags,
                    )
                    if row is not None:
                        inserted.append(_row_to_job(row))
        return inserted

    async def get_queued_jobs(self, limit: int = 15) -> list[NotifiedJob]:
        """Fetch top pending queued jobs (including carry-over overflow from prior cycles)."""
        async with self._pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT *
                FROM jobs
                WHERE status = 'queued'
                ORDER BY fit_score DESC, created_at ASC
                LIMIT $1
                """,
                limit,
            )
        return [_row_to_job(r) for r in rows]

    async def mark_jobs_notified(self, job_ids: list[UUID], telegram_message_id: int) -> None:
        """Mark queued jobs as notified and store the Telegram digest message ID."""
        if not job_ids:
            return
        async with self._pool.acquire() as conn:
            await conn.execute(
                """
                UPDATE jobs
                SET status = 'notified',
                    telegram_message_id = $2,
                    notified_at = now(),
                    updated_at = now()
                WHERE id = ANY($1::uuid[])
                """,
                job_ids,
                telegram_message_id,
            )

    async def get_job(self, job_id: UUID) -> NotifiedJob | None:
        """Fetch a single job by UUID."""
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow("SELECT * FROM jobs WHERE id = $1", job_id)
        return _row_to_job(row) if row is not None else None

    async def transition_job_status(
        self, job_id: UUID, new_status: str
    ) -> tuple[NotifiedJob | None, bool]:
        """Atomically transition a job's status and update funnel_stats once."""
        if new_status not in ("applied", "ignored"):
            raise ValueError(f"Unsupported status transition: {new_status}")

        async with self._pool.acquire() as conn:
            async with conn.transaction():
                existing = await conn.fetchrow(
                    "SELECT * FROM jobs WHERE id = $1 FOR UPDATE",
                    job_id,
                )
                if existing is None:
                    return None, False
                if existing["status"] == new_status:
                    return _row_to_job(existing), False

                updated = await conn.fetchrow(
                    """
                    UPDATE jobs
                    SET status = $2, updated_at = now()
                    WHERE id = $1
                    RETURNING *
                    """,
                    job_id,
                    new_status,
                )
                delta = FunnelDelta(
                    applied=1 if new_status == "applied" else 0,
                    ignored=1 if new_status == "ignored" else 0,
                )
                await self._increment_stats_on_conn(conn, delta)
                return _row_to_job(updated), True

    async def increment_funnel_stats(self, delta: FunnelDelta) -> None:
        """Increment today's funnel counters atomically."""
        async with self._pool.acquire() as conn:
            await self._increment_stats_on_conn(conn, delta)

    async def _increment_stats_on_conn(
        self, conn: asyncpg.Connection, delta: FunnelDelta
    ) -> None:
        await conn.execute(
            """
            INSERT INTO funnel_stats (
                stat_date, scraped, pre_filtered, geo_rejected,
                low_score, notified, drafted, applied, ignored
            )
            VALUES (CURRENT_DATE, $1, $2, $3, $4, $5, $6, $7, $8)
            ON CONFLICT (stat_date) DO UPDATE SET
                scraped = funnel_stats.scraped + EXCLUDED.scraped,
                pre_filtered = funnel_stats.pre_filtered + EXCLUDED.pre_filtered,
                geo_rejected = funnel_stats.geo_rejected + EXCLUDED.geo_rejected,
                low_score = funnel_stats.low_score + EXCLUDED.low_score,
                notified = funnel_stats.notified + EXCLUDED.notified,
                drafted = funnel_stats.drafted + EXCLUDED.drafted,
                applied = funnel_stats.applied + EXCLUDED.applied,
                ignored = funnel_stats.ignored + EXCLUDED.ignored
            """,
            delta.scraped,
            delta.pre_filtered,
            delta.geo_rejected,
            delta.low_score,
            delta.notified,
            delta.drafted,
            delta.applied,
            delta.ignored,
        )

    async def get_funnel_stats(self) -> dict[str, dict[str, int]]:
        """Return aggregated today, 7-day, and all-time funnel statistics in one query."""
        cols = (
            "scraped",
            "pre_filtered",
            "geo_rejected",
            "low_score",
            "notified",
            "drafted",
            "applied",
            "ignored",
        )
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT
                    COALESCE(SUM(scraped) FILTER (WHERE stat_date = CURRENT_DATE), 0) AS today_scraped,
                    COALESCE(SUM(pre_filtered) FILTER (WHERE stat_date = CURRENT_DATE), 0) AS today_pre_filtered,
                    COALESCE(SUM(geo_rejected) FILTER (WHERE stat_date = CURRENT_DATE), 0) AS today_geo_rejected,
                    COALESCE(SUM(low_score) FILTER (WHERE stat_date = CURRENT_DATE), 0) AS today_low_score,
                    COALESCE(SUM(notified) FILTER (WHERE stat_date = CURRENT_DATE), 0) AS today_notified,
                    COALESCE(SUM(drafted) FILTER (WHERE stat_date = CURRENT_DATE), 0) AS today_drafted,
                    COALESCE(SUM(applied) FILTER (WHERE stat_date = CURRENT_DATE), 0) AS today_applied,
                    COALESCE(SUM(ignored) FILTER (WHERE stat_date = CURRENT_DATE), 0) AS today_ignored,

                    COALESCE(SUM(scraped) FILTER (WHERE stat_date >= CURRENT_DATE - INTERVAL '6 days'), 0) AS week_scraped,
                    COALESCE(SUM(pre_filtered) FILTER (WHERE stat_date >= CURRENT_DATE - INTERVAL '6 days'), 0) AS week_pre_filtered,
                    COALESCE(SUM(geo_rejected) FILTER (WHERE stat_date >= CURRENT_DATE - INTERVAL '6 days'), 0) AS week_geo_rejected,
                    COALESCE(SUM(low_score) FILTER (WHERE stat_date >= CURRENT_DATE - INTERVAL '6 days'), 0) AS week_low_score,
                    COALESCE(SUM(notified) FILTER (WHERE stat_date >= CURRENT_DATE - INTERVAL '6 days'), 0) AS week_notified,
                    COALESCE(SUM(drafted) FILTER (WHERE stat_date >= CURRENT_DATE - INTERVAL '6 days'), 0) AS week_drafted,
                    COALESCE(SUM(applied) FILTER (WHERE stat_date >= CURRENT_DATE - INTERVAL '6 days'), 0) AS week_applied,
                    COALESCE(SUM(ignored) FILTER (WHERE stat_date >= CURRENT_DATE - INTERVAL '6 days'), 0) AS week_ignored,

                    COALESCE(SUM(scraped), 0) AS all_scraped,
                    COALESCE(SUM(pre_filtered), 0) AS all_pre_filtered,
                    COALESCE(SUM(geo_rejected), 0) AS all_geo_rejected,
                    COALESCE(SUM(low_score), 0) AS all_low_score,
                    COALESCE(SUM(notified), 0) AS all_notified,
                    COALESCE(SUM(drafted), 0) AS all_drafted,
                    COALESCE(SUM(applied), 0) AS all_applied,
                    COALESCE(SUM(ignored), 0) AS all_ignored
                FROM funnel_stats
                """
            )
        return {
            "today": {c: int(row[f"today_{c}"]) for c in cols},
            "last_7_days": {c: int(row[f"week_{c}"]) for c in cols},
            "all_time": {c: int(row[f"all_{c}"]) for c in cols},
        }

    async def cleanup_expired_records(
        self,
        notified_retention_hours: int = 8,
        seen_retention_days: int = 45,
        queued_retention_hours: int = 24,
        audit_retention_hours: int = 72,
    ) -> dict[str, int]:
        """Prune expired notified/ignored jobs (8h TTL), stale queued jobs (24h), old seen_jobs, audit logs, and expired mutes."""
        async with self._pool.acquire() as conn:
            deleted_jobs = await conn.fetchval(
                """
                WITH deleted AS (
                    DELETE FROM jobs
                    WHERE (
                        status IN ('notified', 'ignored')
                        AND COALESCE(notified_at, created_at) < now() - make_interval(hours => $1)
                    ) OR (
                        status = 'queued'
                        AND created_at < now() - make_interval(hours => $2)
                    )
                    RETURNING 1
                )
                SELECT count(*) FROM deleted
                """,
                notified_retention_hours,
                queued_retention_hours,
            )
            deleted_seen = await conn.fetchval(
                """
                WITH deleted AS (
                    DELETE FROM seen_jobs
                    WHERE first_seen_at < now() - make_interval(days => $1)
                    RETURNING 1
                )
                SELECT count(*) FROM deleted
                """,
                seen_retention_days,
            )
            deleted_mutes = await conn.fetchval(
                """
                WITH deleted AS (
                    DELETE FROM muted_companies
                    WHERE muted_until IS NOT NULL AND muted_until < now()
                    RETURNING 1
                )
                SELECT count(*) FROM deleted
                """
            )
            deleted_audit = await conn.fetchval(
                """
                WITH deleted AS (
                    DELETE FROM scrape_audit
                    WHERE scraped_at < now() - make_interval(hours => $1)
                    RETURNING 1
                )
                SELECT count(*) FROM deleted
                """,
                audit_retention_hours,
            )
        return {
            "jobs_deleted": int(deleted_jobs or 0),
            "seen_deleted": int(deleted_seen or 0),
            "mutes_deleted": int(deleted_mutes or 0),
            "audit_deleted": int(deleted_audit or 0),
        }

    async def mute_company(
        self, pattern: str, days: int | None = 90, reason: str = "manual"
    ) -> datetime | None:
        """Mute a company or domain for `days` (or permanently if days is None or <= 0)."""
        async with self._pool.acquire() as conn:
            if days is None or days <= 0:
                row = await conn.fetchrow(
                    """
                    INSERT INTO muted_companies (pattern, muted_until, reason)
                    VALUES ($1, NULL, $2)
                    ON CONFLICT (pattern) DO UPDATE
                        SET muted_until = NULL,
                            reason = EXCLUDED.reason,
                            created_at = now()
                    RETURNING muted_until
                    """,
                    pattern,
                    reason,
                )
            else:
                row = await conn.fetchrow(
                    """
                    INSERT INTO muted_companies (pattern, muted_until, reason)
                    VALUES ($1, now() + make_interval(days => $2), $3)
                    ON CONFLICT (pattern) DO UPDATE
                        SET muted_until = now() + make_interval(days => $2),
                            reason = EXCLUDED.reason,
                            created_at = now()
                    RETURNING muted_until
                    """,
                    pattern,
                    days,
                    reason,
                )
        return row["muted_until"] if row is not None else None

    async def unmute_company(self, pattern: str) -> bool:
        """Remove a muted company or domain pattern."""
        async with self._pool.acquire() as conn:
            status = await conn.execute(
                "DELETE FROM muted_companies WHERE pattern = $1",
                pattern,
            )
        return status.endswith("1")

    async def list_active_mutes(self) -> list[dict[str, object]]:
        """List all currently active company/domain mutes."""
        async with self._pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT pattern, muted_until, reason, created_at
                FROM muted_companies
                WHERE muted_until IS NULL OR muted_until > now()
                ORDER BY pattern
                """
            )
        return [
            {
                "pattern": str(r["pattern"]),
                "muted_until": r["muted_until"],
                "reason": str(r["reason"] or ""),
                "created_at": r["created_at"],
            }
            for r in rows
        ]

    async def count_recent_applications(
        self, compact_company: str, days: int = 90
    ) -> int:
        """Count 'applied' jobs for a normalized compact company key within `days`."""
        async with self._pool.acquire() as conn:
            count = await conn.fetchval(
                """
                SELECT count(*)
                FROM jobs
                WHERE status = 'applied'
                  AND lower(regexp_replace(company, '[^a-zA-Z0-9]+', '', 'g')) = $1
                  AND updated_at >= now() - make_interval(days => $2)
                """,
                compact_company,
                days,
            )
        return int(count or 0)

    async def record_scrape_audit(self, entries: list[ScrapeAuditEntry]) -> int:
        """Persist evaluated job outcomes for manual monitoring and prompt tuning."""
        if not entries:
            return 0
        rows = [
            (
                e.source[:80],
                e.company[:120],
                e.title[:200],
                e.location[:120],
                e.apply_url[:500],
                e.outcome,
                e.fit_score,
                e.reason[:300],
            )
            for e in entries
        ]
        async with self._pool.acquire() as conn:
            await conn.executemany(
                """
                INSERT INTO scrape_audit (
                    source, company, title, location, apply_url, outcome, fit_score, reason
                )
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
                """,
                rows,
            )
        return len(rows)

    async def list_recent_scrapes(
        self, outcome_filter: str = "all", limit: int = 15
    ) -> list[ScrapeAuditEntry]:
        """Return recent evaluated jobs filtered by outcome ('all', 'triaged', or a single outcome)."""
        clamped = max(1, min(50, limit))
        async with self._pool.acquire() as conn:
            if outcome_filter == "all":
                rows = await conn.fetch(
                    """
                    SELECT source, company, title, location, apply_url, outcome, fit_score, reason, scraped_at
                    FROM scrape_audit
                    ORDER BY scraped_at DESC, id DESC
                    LIMIT $1
                    """,
                    clamped,
                )
            elif outcome_filter == "triaged":
                rows = await conn.fetch(
                    """
                    SELECT source, company, title, location, apply_url, outcome, fit_score, reason, scraped_at
                    FROM scrape_audit
                    WHERE outcome IN ('qualified', 'geo_rejected', 'low_score')
                    ORDER BY scraped_at DESC, id DESC
                    LIMIT $1
                    """,
                    clamped,
                )
            elif outcome_filter in ("pre_filtered", "geo_rejected", "low_score", "qualified"):
                rows = await conn.fetch(
                    """
                    SELECT source, company, title, location, apply_url, outcome, fit_score, reason, scraped_at
                    FROM scrape_audit
                    WHERE outcome = $1
                    ORDER BY scraped_at DESC, id DESC
                    LIMIT $2
                    """,
                    outcome_filter,
                    clamped,
                )
            else:
                raise ValueError(f"Unsupported outcome_filter: {outcome_filter}")
        return [
            ScrapeAuditEntry(
                source=str(r["source"]),
                company=str(r["company"]),
                title=str(r["title"]),
                location=str(r["location"] or ""),
                apply_url=str(r["apply_url"] or ""),
                outcome=str(r["outcome"]),
                fit_score=r["fit_score"],
                reason=str(r["reason"] or ""),
                scraped_at=r["scraped_at"],
            )
            for r in rows
        ]

    async def get_recent_scrape_summary(self, hours: int = 24) -> dict[str, int]:
        """Return counts per outcome for scrape_audit rows within the last `hours`."""
        async with self._pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT outcome, count(*) AS cnt
                FROM scrape_audit
                WHERE scraped_at >= now() - make_interval(hours => $1)
                GROUP BY outcome
                """,
                hours,
            )
        counts = {
            "pre_filtered": 0,
            "geo_rejected": 0,
            "low_score": 0,
            "qualified": 0,
        }
        for r in rows:
            key = str(r["outcome"])
            if key in counts:
                counts[key] = int(r["cnt"])
        return counts
