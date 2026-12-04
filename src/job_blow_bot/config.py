"""Application settings and YAML config loaders."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class CandidateConfig(BaseModel):
    """Candidate profile metadata used in LLM triage and application drafting."""

    headline: str = "Senior Software Engineer"
    location: str = "Ukraine"
    timezone: str = "EET (UTC+2 / UTC+3)"
    employment_type: str = "B2B / independent contractor"
    work_authorization: str = "No US or EU residency or work permit"
    summary: str = ""
    core_skills: list[str] = Field(default_factory=list)
    preferred_focus: list[str] = Field(default_factory=list)
    avoid_specialties: list[str] = Field(default_factory=list)


class TriageConfig(BaseModel):
    """LLM scoring and digest threshold configuration."""

    min_fit_score: int = Field(default=7, ge=1, le=10)
    max_alerts_per_digest: int = Field(default=15, ge=1, le=50)
    max_description_chars: int = Field(default=4000, ge=500, le=12000)
    max_triage_per_cycle: int = Field(default=60, ge=5, le=500)


class FiltersConfig(BaseModel):
    """Deterministic pre-filter keyword and geo-exclusion configuration."""

    include_title_keywords: list[str] = Field(default_factory=list)
    priority_keywords: list[str] = Field(default_factory=list)
    exclude_title_keywords: list[str] = Field(default_factory=list)
    hard_geo_exclude_patterns: list[str] = Field(default_factory=list)
    muted_companies: list[str] = Field(default_factory=list)
    max_applications_per_company: int = Field(default=2, ge=0, le=50)
    application_cooldown_days: int = Field(default=90, ge=1, le=365)


class JobSpyRegion(BaseModel):
    """Target region definition for JobSpy board scraping."""

    name: str
    location: str
    country_indeed: str = "USA"


class JobSpyConfig(BaseModel):
    """Configuration for isolated python-jobspy subprocess scraping."""

    sites: list[str] = Field(default_factory=lambda: ["indeed", "linkedin", "glassdoor", "google"])
    search_terms: list[str] = Field(default_factory=lambda: ["Remote Senior Python Engineer"])
    regions: list[JobSpyRegion] = Field(default_factory=list)
    results_wanted: int = Field(default=15, ge=1, le=50)
    hours_old: int = Field(default=24, ge=1, le=168)


class ProfileConfig(BaseModel):
    """Parsed representation of config/profile.yaml."""

    candidate: CandidateConfig = Field(default_factory=CandidateConfig)
    triage: TriageConfig = Field(default_factory=TriageConfig)
    filters: FiltersConfig = Field(default_factory=FiltersConfig)
    feeds: dict[str, bool] = Field(
        default_factory=lambda: {
            "remoteok": True,
            "weworkremotely": True,
            "remotive": True,
            "himalayas": True,
        }
    )
    jobspy: JobSpyConfig = Field(default_factory=JobSpyConfig)


class Settings(BaseSettings):
    """Runtime settings loaded from environment / .env file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_url: str = ""
    telegram_bot_token: str = ""
    allowed_telegram_user_id: int = 0

    gemini_api_key: str = ""
    llm_triage_model: str = "gemini-3.5-flash-lite"
    llm_draft_model: str = "gemini-3.5-flash"
    llm_rpm_limit: int = Field(default=10, ge=1, le=120)
    llm_max_concurrency: int = Field(default=2, ge=1, le=5)

    http_max_concurrency: int = Field(default=3, ge=1, le=20)
    scan_interval_minutes: int = Field(default=60, ge=5, le=1440)

    notified_retention_hours: int = Field(default=8, ge=1, le=720)
    seen_retention_days: int = Field(default=45, ge=1, le=365)
    audit_retention_hours: int = Field(default=72, ge=1, le=720)

    worker_trigger_host: str = "127.0.0.1"
    worker_trigger_port: int = Field(default=8765, ge=1024, le=65535)
    worker_trigger_secret: str = ""

    profile_config_path: Path = Path("config/profile.yaml")
    companies_config_path: Path = Path("config/companies.yaml")
    resume_path: Path = Path("docs/resume.md")

    jobspy_enabled: bool = True
    jobspy_timeout_seconds: int = Field(default=180, ge=15, le=600)
    jobspy_proxies: str = ""

    log_level: str = "INFO"

    def require_worker_secrets(self) -> None:
        """Validate required secrets for live worker execution."""
        missing = [
            name
            for name, val in (
                ("DATABASE_URL", self.database_url),
                ("TELEGRAM_BOT_TOKEN", self.telegram_bot_token),
                ("ALLOWED_TELEGRAM_USER_ID", self.allowed_telegram_user_id),
                ("GEMINI_API_KEY", self.gemini_api_key),
            )
            if not val
        ]
        if missing:
            raise ValueError(f"Missing required environment settings: {', '.join(missing)}")

    def require_bot_secrets(self) -> None:
        """Validate required secrets for live Telegram bot execution."""
        missing = [
            name
            for name, val in (
                ("DATABASE_URL", self.database_url),
                ("TELEGRAM_BOT_TOKEN", self.telegram_bot_token),
                ("ALLOWED_TELEGRAM_USER_ID", self.allowed_telegram_user_id),
            )
            if not val
        ]
        if missing:
            raise ValueError(f"Missing required environment settings: {', '.join(missing)}")

    def parsed_jobspy_proxies(self) -> list[str]:
        """Return configured JobSpy proxies as a clean list."""
        if not self.jobspy_proxies.strip():
            return []
        return [p.strip() for p in self.jobspy_proxies.split(",") if p.strip()]


def load_profile_config(path: Path) -> ProfileConfig:
    """Load and validate profile.yaml; return defaults if file is absent."""
    if not path.exists():
        return ProfileConfig()
    data: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return ProfileConfig.model_validate(data)


def load_companies_config(path: Path) -> list[tuple[str, str]]:
    """Load (provider, slug) pairs from config/companies.yaml."""
    if not path.exists():
        return []
    data: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    pairs: list[tuple[str, str]] = []
    for provider in ("greenhouse", "lever", "ashby", "workable"):
        slugs = data.get(provider) or []
        for slug in slugs:
            cleaned = str(slug).strip()
            if cleaned:
                pairs.append((provider, cleaned))
    return pairs
