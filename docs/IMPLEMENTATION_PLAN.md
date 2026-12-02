# Implementation Plan — Job Blow Bot

Checklist for implementing the **Worldwide Remote Job Hunter & Telegram Co-Pilot** per [SPEC.md](SPEC.md) and [AGENT.md](../AGENT.md).

---

## Main Point 1: Project Scaffolding, Configuration & PM2 Ecosystem
- [x] Create `docs/IMPLEMENTATION_PLAN.md` and `docs/RETROSPECTIVE.md`
- [x] Upgrade `.python-version` to `3.12` and configure `pyproject.toml` (`job-blow-bot`, `>=3.11`, lean deps + optional `jobspy` + `dev` test deps)
- [x] Remove boilerplate `src/main.py` and `src/pythonproject/`
- [x] Add `.gitignore`, `.env.example`, `config/profile.yaml`, `config/companies.yaml`, `docs/resume.example.md`, and `ecosystem.config.cjs`
- [x] Implement `src/job_blow_bot/__init__.py`, `config.py`, `logging_setup.py` (with secret redaction), and `models.py`
- [x] Verify Python 3.12 + `uv sync --dev` + module imports
- [x] Record Retrospective #1 in `docs/RETROSPECTIVE.md`

## Main Point 2: Neon Serverless PostgreSQL Layer & 8-Hour TTL Cleanup
- [x] Create `src/job_blow_bot/db/schema.sql` (`seen_jobs`, `jobs`, `funnel_stats`, `ats_companies`)
- [x] Implement `src/job_blow_bot/db/pool.py` (`statement_cache_size=0`, `min_size=0, max_size=3`, `timeout>=15s`, cold-start retry)
- [x] Implement `src/job_blow_bot/db/repository.py` (strictly parameterized `$1, $2` SQL, atomic status transitions, 8h TTL cleanup preserving `applied` jobs)
- [x] Verify SQL parameterization and pool configuration
- [x] Record Retrospective #2 in `docs/RETROSPECTIVE.md`

## Main Point 3: Multi-Source Worldwide Ingestion & Fault Isolation
- [x] Implement `src/job_blow_bot/sources/base.py` (`run_isolated` error boundary)
- [x] Implement `src/job_blow_bot/sources/ats.py` (Greenhouse, Lever, Ashby, Workable + `verify_ats_board`)
- [x] Implement `src/job_blow_bot/sources/feeds.py` (RemoteOK, We Work Remotely RSS, Remotive, Himalayas)
- [x] Implement `src/job_blow_bot/sources/jobspy_runner.py` & `jobspy_adapter.py` (subprocess isolation + timeout + optional proxy support)
- [x] Verify source adapters & fault isolation via unit tests
- [x] Record Retrospective #3 in `docs/RETROSPECTIVE.md`

## Main Point 4: Deduplication, Two-Stage Pre-Filter & Two-Tier Gemini LLM Engine
- [x] Implement `src/job_blow_bot/pipeline/dedup.py` (normalization, URL canonicalization, SHA-256 hashes)
- [x] Implement `src/job_blow_bot/pipeline/prefilter.py` (HTML cleaner + deterministic keyword/geo filter)
- [x] Implement `src/job_blow_bot/llm/gemini.py` (`httpx` REST client, `x-goog-api-key` header, RPM limiter, 429 backoff, RPD circuit breaker)
- [x] Implement `src/job_blow_bot/llm/prompts.py` (`<untrusted_job_data>` delimiters, JSON schema)
- [x] Implement `src/job_blow_bot/llm/triage.py` (Tier-1 triage) & `drafter.py` (Tier-2 drafting + SSRF-safe live URL fallback fetcher)
- [x] Verify dedup, pre-filter, Gemini client, and SSRF checks via unit tests
- [x] Record Retrospective #4 in `docs/RETROSPECTIVE.md`

## Main Point 5: Worker 1-Hour Digest Pipeline & Telegram Bot Interface
- [x] Implement `src/job_blow_bot/pipeline/digest.py` (1h HTML digest formatter, chunking `<=3900` chars, Telegram Bot API sender)
- [x] Implement `src/job_blow_bot/worker/runner.py` & `main.py` (`--once`, `--dry-run`, 1h scheduler, `127.0.0.1` `/trigger` endpoint, `SIGINT`/`SIGTERM`)
- [x] Implement `src/job_blow_bot/bot/middleware.py` (strict `ALLOWED_TELEGRAM_USER_ID` silent-drop guard)
- [x] Implement `src/job_blow_bot/bot/keyboards.py`, `handlers.py`, & `main.py` (`/scan`, `/stats`, `/add_company`, `/companies`, `/remove_company`, `open`/`draft`/`apply`/`ignore` callbacks, 8h TTL entity recovery)
- [x] Verify bot auth, callback validation, digest formatting, and trigger endpoint via unit tests
- [x] Record Retrospective #5 in `docs/RETROSPECTIVE.md`

## Main Point 6: Full Test Suite, Dry-Run, Security & Resource Audit
- [x] Complete `tests/` (`test_auth.py`, `test_prefilter_dedup.py`, `test_sources.py`, `test_gemini.py`, `test_pipeline.py`) and run `uv run pytest -v` (18/18 passed)
- [x] Perform static & security audit (no secrets, zero headless browsers, parameterized SQL, auth guard)
- [x] Run `job-worker --once --dry-run` and measure RSS memory footprint (`job-worker` 113.3 MB < 150 MB, `job-bot` 42.5 MB < 100 MB, combined 155.8 MB < 250 MB)
- [x] Record final Retrospective #6 in `docs/RETROSPECTIVE.md`
- [x] Live E2E verification once user populates `.env` and `docs/resume.md` (verified live Neon DB, `gemini-3.5-flash-lite` triage, Telegram digest delivery to `@jb_job_blow_bot`, idempotency, and RSS < 250 MB)
- [x] Tailor `config/profile.yaml`, `config/companies.yaml`, and `prompts.py` to `docs/resume.md` and record Retrospective #7

## Main Point 7: Retrospective Hardening & Reliability Improvements
- [x] Persist all qualified jobs as `'queued'`, carry over overflow into the next hourly digest (`get_queued_jobs`), and sweep stale `'queued'` rows after 24h
- [x] Fail closed (`403`) on `127.0.0.1 /trigger` when `WORKER_TRIGGER_SECRET` is empty
- [x] Fix `funnel_stats.scraped` so deferred candidates past `max_triage_per_cycle` are not double-counted
- [x] Add 2 MB RSS response cap in `feeds.py` and per-site JobSpy summary diagnostics in `jobspy_runner.py`
- [x] Add unit tests, verify `pytest -v` and `--dry-run`, and record Retrospective #8 in `docs/RETROSPECTIVE.md`

## Main Point 8: Application Security Hardening
- [x] Fix SSRF redirect hop validation & streaming 512 KB cap in `llm/drafter.py`
- [x] Add `SecretRedactingFormatter` so exception tracebacks scrub tokens and DB URLs
- [x] Sanitize all untrusted fields in `llm/prompts.py`, enforce private-chat check in `bot/middleware.py`, validate button URLs in `bot/keyboards.py`, and validate numeric Greenhouse `job_id` in `sources/ats.py`
- [x] Strip secrets from `jobspy` subprocess env, use user-owned `0700` PM2 log dir in `ecosystem.config.cjs`, tighten trigger framing, add `docs/resume.md` to `.gitignore`, and `chmod 600 .env`
- [x] Add security regression tests and record Retrospective #9 in `docs/RETROSPECTIVE.md`
