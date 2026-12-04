-- Idempotent schema for Job Blow Bot on Neon Serverless PostgreSQL.

CREATE TABLE IF NOT EXISTS seen_jobs (
    dedup_hash TEXT PRIMARY KEY,
    url_hash TEXT UNIQUE NOT NULL,
    source TEXT NOT NULL,
    outcome TEXT NOT NULL,
    first_seen_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_seen_jobs_first_seen_at
    ON seen_jobs (first_seen_at);

CREATE TABLE IF NOT EXISTS jobs (
    id UUID PRIMARY KEY,
    dedup_hash TEXT UNIQUE NOT NULL,
    source TEXT NOT NULL,
    company TEXT NOT NULL,
    title TEXT NOT NULL,
    apply_url TEXT NOT NULL,
    fit_score SMALLINT NOT NULL,
    geo_note TEXT NOT NULL DEFAULT '',
    compensation TEXT NOT NULL DEFAULT '',
    tech_stack TEXT[] NOT NULL DEFAULT '{}',
    summary TEXT NOT NULL DEFAULT '',
    red_flags TEXT[] NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'notified', 'applied', 'ignored')),
    telegram_message_id BIGINT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    notified_at TIMESTAMPTZ,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_jobs_status_notified_at
    ON jobs (status, notified_at);

CREATE TABLE IF NOT EXISTS funnel_stats (
    stat_date DATE PRIMARY KEY DEFAULT CURRENT_DATE,
    scraped INTEGER NOT NULL DEFAULT 0,
    pre_filtered INTEGER NOT NULL DEFAULT 0,
    geo_rejected INTEGER NOT NULL DEFAULT 0,
    low_score INTEGER NOT NULL DEFAULT 0,
    notified INTEGER NOT NULL DEFAULT 0,
    drafted INTEGER NOT NULL DEFAULT 0,
    applied INTEGER NOT NULL DEFAULT 0,
    ignored INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS ats_companies (
    id SERIAL PRIMARY KEY,
    provider TEXT NOT NULL CHECK (provider IN ('greenhouse', 'lever', 'ashby', 'workable')),
    slug TEXT NOT NULL,
    display_name TEXT NOT NULL DEFAULT '',
    enabled BOOLEAN NOT NULL DEFAULT true,
    added_via TEXT NOT NULL DEFAULT 'config',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (provider, slug)
);

CREATE TABLE IF NOT EXISTS muted_companies (
    pattern TEXT PRIMARY KEY,
    muted_until TIMESTAMPTZ,
    reason TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_muted_companies_until
    ON muted_companies (muted_until);

CREATE TABLE IF NOT EXISTS scrape_audit (
    id BIGSERIAL PRIMARY KEY,
    scraped_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    source TEXT NOT NULL,
    company TEXT NOT NULL,
    title TEXT NOT NULL,
    location TEXT NOT NULL DEFAULT '',
    apply_url TEXT NOT NULL DEFAULT '',
    outcome TEXT NOT NULL CHECK (outcome IN ('pre_filtered', 'geo_rejected', 'low_score', 'qualified')),
    fit_score SMALLINT,
    reason TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_scrape_audit_scraped_at
    ON scrape_audit (scraped_at DESC);

CREATE INDEX IF NOT EXISTS idx_scrape_audit_outcome_scraped_at
    ON scrape_audit (outcome, scraped_at DESC);
