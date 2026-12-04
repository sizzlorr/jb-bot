"""Core domain models shared across ingestion, triage, storage, and Telegram."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from uuid import UUID, uuid4


@dataclass(slots=True)
class RawJob:
    """Normalized raw job listing produced by any ingestion adapter."""

    source: str
    company: str
    title: str
    apply_url: str
    location: str = ""
    description: str = ""
    compensation: str = ""
    posted_at: str = ""
    detail_url: str = ""
    dedup_hash: str = ""
    url_hash: str = ""


@dataclass(slots=True)
class TriageResult:
    """Structured Tier-1 LLM evaluation of a job posting."""

    geo_eligible: bool
    geo_reason: str
    fit_score: int
    compensation: str = ""
    tech_stack: list[str] = field(default_factory=list)
    summary: str = ""
    red_flags: list[str] = field(default_factory=list)


@dataclass(slots=True)
class NotifiedJob:
    """Compact high-fit job persisted in Neon (without raw HTML descriptions)."""

    dedup_hash: str
    source: str
    company: str
    title: str
    apply_url: str
    fit_score: int
    geo_note: str
    compensation: str
    tech_stack: list[str]
    summary: str
    red_flags: list[str]
    id: UUID = field(default_factory=uuid4)
    status: str = "queued"
    telegram_message_id: int | None = None
    created_at: datetime | None = None
    notified_at: datetime | None = None


@dataclass(slots=True)
class CompanyTarget:
    """Configured ATS board target."""

    provider: str
    slug: str
    display_name: str = ""
    enabled: bool = True
    added_via: str = "config"


@dataclass(slots=True)
class SourceOutcome:
    """Isolated execution outcome for a single ingestion adapter/board."""

    source: str
    jobs: list[RawJob] = field(default_factory=list)
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None


@dataclass(slots=True)
class FunnelDelta:
    """Incremental funnel counts for a single worker cycle or bot action."""

    scraped: int = 0
    pre_filtered: int = 0
    geo_rejected: int = 0
    low_score: int = 0
    notified: int = 0
    drafted: int = 0
    applied: int = 0
    ignored: int = 0


@dataclass(slots=True)
class ScrapeAuditEntry:
    """Compact audit record of an evaluated job for manual monitoring and prompt tuning."""

    source: str
    company: str
    title: str
    location: str
    apply_url: str
    outcome: str
    fit_score: int | None = None
    reason: str = ""
    scraped_at: datetime | None = None
