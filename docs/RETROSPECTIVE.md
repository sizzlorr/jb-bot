# Retrospective Log — Job Blow Bot

Running engineering retrospective across each main implementation milestone. Focus areas: Raspberry Pi ARM64 memory ceiling (<250 MB total), Neon Serverless PostgreSQL free-tier efficiency, Gemini Free Plan quota resilience, security, and code quality.

---

## Retrospective #1 — Project Scaffolding, Configuration & PM2 Ecosystem (2026-12-02)

### What Was Built & Observations
- Upgraded Python to `3.12` and resolved all core dependencies (`36` packages total, zero browser/Selenium/Playwright/NumPy bloat in the base runtime).
- Kept `python-jobspy` isolated as an optional extra (`[project.optional-dependencies] jobspy`) so `job-bot` never loads `pandas`/`numpy`, and `job-worker` can spawn it strictly as a short-lived child process.
- `ecosystem.config.cjs` enforces `max_memory_restart` (`145M` / `95M`) and routes logs to `/tmp/pm2-job-*.log` (tmpfs on Raspberry Pi OS), eliminating SD-card write churn from stdout logs.
- `SecretRedactingFilter` scrubs explicit secrets plus regex-matched Postgres URLs, Telegram bot tokens, and Google API keys (`AIza...`) across both log message strings and format args.

### Suggestions & Potential Improvements
1. **Verify `config/companies.yaml` Slugs Against Live ATS Endpoints:** Starter slugs (`gitlab`, `posthog`, `linear`, etc.) should be verified during the Point 6 `--dry-run` against real public ATS APIs—if any company migrated ATS providers, swap or remove dead slugs in `config/companies.yaml` so logs stay clean.
2. **PM2 Log Rotation Fallback:** If the Raspberry Pi does not mount `/tmp` as `tmpfs`, `/tmp/pm2-job-*.log` will still hit the SD card. Adding `pm2 install pm2-logrotate` (e.g., `max_size 5M`, `retain 2`) in the deployment README/notes is a worthwhile safeguard.
3. **Config Validation on Startup:** `Settings.require_worker_secrets()` / `require_bot_secrets()` checks non-empty values; during Point 5 we should also ensure `WORKER_TRIGGER_SECRET` is either required or auto-warned when empty in live daemon mode so `/trigger` on `127.0.0.1` is never unauthenticated.

## Retrospective #2 — Neon Serverless PostgreSQL Layer & 8-Hour TTL Cleanup (2026-12-02)

### What Was Built & Observations
- `schema.sql` separates high-volume deduplication (`seen_jobs`, ~70 bytes/row) from compact notified job metadata (`jobs`, no raw HTML descriptions) and permanent daily aggregates (`funnel_stats`).
- `pool.py` configures `statement_cache_size=0` (critical for Neon `-pooler` / PgBouncer transaction pooling), `min_size=0, max_size=3`, `timeout=15s`, and 3-attempt backoff to absorb 5-minute scale-to-zero wakeups.
- `repository.py` uses 100% static parameterized SQL (`$1, $2`)—even refactoring `get_funnel_stats()` into a single `FILTER (WHERE ...)` query so there is zero string formatting and only one Neon round-trip per `/stats` command.
- `cleanup_expired_records(notified_retention_hours=8)` deletes expired `notified` and `ignored` rows after 8 hours while preserving `applied` rows and `funnel_stats` history.

### Suggestions & Potential Improvements
1. **Batch `upsert_queued_jobs` with `UNNEST`:** Currently `upsert_queued_jobs` loops per job inside one transaction (typically ≤15 jobs per 1h digest, so <50ms total). If `max_alerts_per_digest` ever grows to 100+, replacing the loop with a single `INSERT ... SELECT * FROM UNNEST(...)` would cut round-trips from N to 1.
2. **Orphan `queued` Cleanup:** Notice `cleanup_expired_records` currently deletes `status IN ('notified', 'ignored')`. If a worker crashed right after inserting `'queued'` jobs and before Telegram delivery, those `'queued'` rows would stay queued. Worth checking in Point 5 (`runner.py`) whether stale `'queued'` rows older than 8h should either be included in the next digest or pruned after 24h.
3. **Time-Zone Alignment on `CURRENT_DATE`:** `funnel_stats` uses Postgres `CURRENT_DATE` (UTC on Neon). That is clean and consistent across processes, though `/stats` should note "(UTC)" so daily counters around midnight Kyiv time aren't surprising.

## Retrospective #3 — Multi-Source Worldwide Ingestion & Fault Isolation (2026-12-02)

### What Was Built & Observations
- Implemented all 4 direct public ATS adapters (`greenhouse`, `lever`, `ashby`, `workable`), all 4 global remote feeds (`remoteok`, `weworkremotely` RSS, `remotive`, `himalayas`), and the subprocess-isolated `python-jobspy` runner (`jobspy_runner.py` + `jobspy_adapter.py`).
- Every adapter and every company board executes inside `run_isolated(...)` under a shared `asyncio.Semaphore` so a single 429, 403 Cloudflare challenge, XML glitch, or timeout logs a structured warning without aborting other boards.
- Verified with `respx` in `tests/test_sources.py` (3/3 passing): mixed 200/429/403 responses cleanly return partial successes and errors.

### Suggestions & Potential Improvements
1. **JobSpy Subprocess Execution Time on Pi:** Iterating `4 sites × 3 regions × 3 search terms = 36` sequential calls inside `jobspy_runner.py` could approach `JOBSPY_TIMEOUT_SECONDS=120` if LinkedIn/Glassdoor stall on requests. Keep `results_wanted` modest (`15`) and consider narrowing `jobspy.sites` or `search_terms` in `config/profile.yaml` if timeouts occur on ARM64.
2. **XML XXE Hardening for RSS:** `fetch_wwr` uses Python 3.12's `xml.etree.ElementTree.fromstring()`, which disables external entity expansion by default in Python's expat parser. That is safe, and still worth keeping an explicit size check on feed responses in future hardening.
3. **Subprocess Output Granularity:** Currently `jobspy_adapter.py` returns one `SourceOutcome(source="jobspy", ...)`. Adding per-site counts to the runner stderr summary will make it easier to spot when Glassdoor or LinkedIn specifically starts 429ing.

## Retrospective #4 — Deduplication, Pre-Filter & Two-Tier Gemini LLM Engine (2026-12-02)

### What Was Built & Observations
- `dedup.py` strips corporate suffixes and tracking parameters (`utm_*`, `gh_src`, `ref`, etc.) and hashes both `(company|title)` and canonicalized URLs so cross-board duplicates are eliminated before hitting Neon or Gemini.
- `prefilter.py` strips `<script>`, `<style>`, `<noscript>`, and HTML tags via `BeautifulSoup`, caches compiled geo-exclusion regexes via `@lru_cache`, and rejects irrelevant or hard-geo-locked roles deterministically for zero token cost.
- `gemini.py` uses direct `httpx` REST calls (no `google-genai` SDK footprint), sends the API key via `x-goog-api-key` header (never in URLs), enforces an async rolling-window RPM limiter (`LLM_RPM_LIMIT=10`), and trips `DailyQuotaExhaustedError` cleanly so remaining untriaged jobs aren't falsely marked as seen.
- `drafter.py` includes `validate_public_http_url()` (blocking loopback, private, link-local, multicast, and unresolvable hosts + redirect target re-validation) before fetching live job pages on-the-fly after the 8-hour DB TTL expires.

### Suggestions & Potential Improvements
1. **Free-Tier RPD Budget Guardrail per Cycle:** `gemini-2.5-flash-lite` free tier typically caps around ~1,000 RPD (and `gemini-2.5-flash` lower). On the very first scan across all ATS boards + feeds + JobSpy, 300+ jobs could pass `prefilter_job`. Capping Tier-1 triage per hourly cycle (e.g., prioritizing direct ATS boards first or sorting newest-first) prevents burning an entire day's RPD in minute 1. We can add a `max_triage_per_cycle` safety cap in `runner.py` or `TriageConfig` (or process ATS boards before broad feeds).
2. **DNS Rebinding Note in `fetch_live_job_text`:** `validate_public_http_url` checks resolved IPs before `httpx` makes the request and again on `resp.url`. For a single-user Pi bot hitting job links from Telegram, that is strong SSRF protection; pinning the resolved IP in transport is unnecessary complexity here.
3. **Resume Fallback Notice:** When `docs/resume.md` is missing and `drafter.py` falls back to `docs/resume.example.md`, it would be helpful in Point 5's `/draft` Telegram response to prepend a 1-line note if the template resume was used so the user knows to drop their real `docs/resume.md`.

## Retrospective #5 — Worker 1-Hour Digest Pipeline & Telegram Bot Interface (2026-12-02)

### What Was Built & Observations
- `pipeline/digest.py` groups all qualified roles from the 1-hour cycle into scannable HTML digest messages (`<= 3850` chars/chunk, HTML-escaped) with direct clickable apply links and compact `#idx Company · Score/10` inline buttons.
- `worker/runner.py` opens and closes the Neon pool around the fast DB steps (sync companies, check `seen_jobs`, write results + 8h TTL cleanup) while keeping the pool closed during slow scraping and LLM triage, allowing Neon to scale to zero between hourly cycles.
- `worker/main.py` runs an authenticated `127.0.0.1` `/trigger` endpoint (`hmac.compare_digest` on `X-Trigger-Secret`) so `/scan` wakes `job-worker` immediately without any DB polling loop.
- `bot/middleware.py` enforces `user.id == ALLOWED_TELEGRAM_USER_ID` at `dp.update.outer_middleware`, silently dropping unauthorized updates before any handler or DB call executes.
- `bot/handlers.py` supports 8-hour TTL entity recovery (`recover_job_from_message`): even after un-applied jobs are pruned from Neon after 8 hours, tapping a job button in Telegram recovers the title, company, and apply URL from the message's `text_link` entities and drafts a tailored application live!

### Suggestions & Potential Improvements
1. **Stale `'queued'` Row Recovery / Cleanup:** In `worker/runner.py`, if the worker process crashes *after* `upsert_queued_jobs` and *before* `mark_jobs_notified`, those rows remain `'queued'` and wouldn't match `status IN ('notified', 'ignored')` in `cleanup_expired_records`. Expanding `cleanup_expired_records` or adding a 24h stale-queued sweep ensures zero stray rows accumulate.
2. **Seen-Job Recording Timing on Digest Cap:** Currently, if 25 jobs qualify in one cycle and `max_alerts_per_digest` is `15`, the remaining 10 qualified jobs are marked `seen_jobs` (`qualified`) without being sent. That keeps digests tight and avoids spam, though an alternative improvement would be keeping overflow jobs `'queued'` for the next 1h digest if fewer new jobs arrive.
3. **Require Non-Empty `WORKER_TRIGGER_SECRET` in Production:** Currently an empty `WORKER_TRIGGER_SECRET` logs a warning and skips HMAC rejection on `127.0.0.1`. Requiring a non-empty secret (or rejecting `/trigger` when unset) hardens multi-user local hosts.

## Retrospective #6 — Full Test Suite, Memory Optimization & Security Audit (2026-12-02)

### Memory Profiling Breakthroughs (Before vs. After)
Real RSS profiling on `aarch64` caught two major memory spikes that unit tests alone would have missed:
1. **`aiogram` Import Overhead (`job-bot`: 169.6 MB → 42.5 MB):** Importing `aiogram` alone added **+131.9 MB** RSS due to its hundreds of generated Pydantic Bot API models and `aiohttp` stack. Replacing it with a focused ~80-line `httpx` Telegram long-polling client (`bot/telegram_api.py`) cut `job-bot` RSS by **75%** while keeping strict `SingleUserAuthGuard`, concurrent task dispatch, and zero-blocking UI responsiveness.
2. **Bulk HTML & `BeautifulSoup` Allocation (`job-worker`: 190.6 MB → 113.3 MB):**
   - Replaced `BeautifulSoup` DOM trees with a streaming stdlib `html.parser.HTMLParser` (`_TextExtractor`) with an early character budget (`max_chars + 250`).
   - Removed `?content=true` from `fetch_greenhouse` (which had been downloading 9.6 MB raw JSON from `cloudflare`, 3.8 MB from `gitlab`, 3.6 MB from `canonical` simultaneously) and replaced it with lazy per-job enrichment (`enrich_greenhouse_description`) *only* for candidates that pass title pre-filtering.
   - Combined footprint (`42.5 + 113.3 = 155.8 MB`) sits comfortably under the **250 MB** Raspberry Pi ceiling (~94 MB headroom).

### Security & Reliability Audit Summary
- **Single-User Auth:** `SingleUserAuthGuard` inspects all incoming Telegram updates (`message`, `edited_message`, `callback_query`, `inline_query`, `my_chat_member`) before any handler or DB query executes; verified in `tests/test_auth.py`.
- **SQL Injection:** AST verification in `tests/test_pipeline.py` confirms 100% static SQL string literals with `$1, $2` parameterization across `db/repository.py`.
- **Prompt Injection & SSRF:** Untrusted job text is isolated inside `<untrusted_job_data>` delimiters; live URL fetches for post-TTL drafting validate `http`/`https` and block loopback, private, link-local, multicast, and unresolvable IPs (`tests/test_gemini.py`).
- **Gemini Free Plan Protection:** Added `max_triage_per_cycle=60` (prioritizing direct ATS boards first) on top of `LLM_RPM_LIMIT=10` and the `DailyQuotaExhaustedError` circuit breaker, preventing cold-start bursts (500+ pre-filtered jobs) from exhausting daily RPD in a single cycle.

### Remaining Suggestions for Production on Raspberry Pi
1. **Optional `python-jobspy` Memory Tuning:** When installing `uv sync --extra jobspy` on the Pi, monitor RSS inside the short-lived `jobspy_runner.py` child process. On a 1 GB Pi (e.g., Pi 3B+/Zero 2 W), ensure swap or narrow `jobspy.sites`/`search_terms` in `config/profile.yaml` if needed.
2. **Stale `'queued'` Sweep:** As noted in Retrospective #5, adding a 24h fallback sweep for `status = 'queued'` in `cleanup_expired_records` protects against orphan rows if PM2 restarts mid-digest.
3. **Live E2E Verification Next:** Populate `.env` (Neon `-pooler` URL, Telegram bot token + user ID, Gemini API key, random `WORKER_TRIGGER_SECRET`) and `docs/resume.md`, then run `.venv/bin/python -m job_blow_bot.worker.main --once` twice to verify Neon schema init, Gemini triage, Telegram 1h digest delivery, 8h TTL cleanup, and repeat-run idempotency.

## Retrospective #7 — Resume Alignment & Live End-to-End Verification (2026-12-02)

### What Was Built & Verified Live
- **Resume-Aligned Config & Prompts:** Extended `CandidateConfig` (`headline`, `summary`, `core_skills`, `avoid_specialties`), updated `build_triage_prompt` in `llm/prompts.py`, and tailored `config/profile.yaml` + `config/companies.yaml` to the candidate's actual stack (`TypeScript`, `Angular`, `React 19`, `Node.js`, `n8n`, `LangGraph / Hybrid RAG / MCP`, `Playwright/CDP`, `Python/FastAPI`, `.NET`, `PostgreSQL`). Verified all 13 ATS company boards live (`n8n`, `langchain`, `elevenlabs`, `linear`, `posthog`, `supabase`, `zapier`, `vercel`, `gitlab`, `cloudflare`, `canonical`, `figma`, `toggl`).
- **Gemini 2.5 → 3.5 Migration & Latency Hardening:** Live API testing caught that `gemini-2.5-flash-lite` and `gemini-2.5-flash` return HTTP 404 for new API keys. Migrated defaults to `gemini-3.5-flash-lite` (triage, `thinkingLevel: "minimal"`, **1.12s** single-call latency) and `gemini-3.5-flash` (drafting), filtered `thought` parts in `_parse_text_response`, added HTTP 404 fail-fast (`ModelNotFoundError`), and added network timeout retries in `gemini.py`.
- **Live Single-Cycle Worker Metrics (`job-worker --once`):**
  - `sources=18/18` healthy | `new=1961` | `pre_filtered=1587` | `triaged=60` | `geo_rej=42` | `low=4` | **`notified=14`** delivered to Telegram | **Peak RSS: 103.7 MB**.
  - Top live matches scored `9–10/10` (e.g., `Senior Product Engineer (TS/NodeJS/Vue) @ n8n`, `Forward Deployed Engineer - EMEA @ n8n`, `Staff Platform Engineer, Agentic Engineering @ n8n`, `Senior / Staff Product Engineer @ linear`).
  - Neon DB confirmed `ats_companies=13`, `seen_jobs=1647`, `jobs=14`, `re_insert_count=0` (100% idempotent).
- **Live Bot Connectivity & Tests:** Telegram `getMe` succeeded (`@jb_job_blow_bot`), smoke-test RSS `50.7 MB`, and all **19/19** pytest tests pass in `0.21s`.

### Remaining Suggestions
1. **Interactive Telegram Verification:** Start `job-bot` and test tapping `[#1 ...]` → `[📝 Draft Application]` / `[✅ Applied]` / `[🚫 Ignore]` on the 14-job digest already sitting in your Telegram chat, plus `/stats`, `/companies`, and `/scan`.
2. **Optional `python-jobspy` on Raspberry Pi:** Once deployed to the Pi, run `uv sync --extra jobspy` if you want LinkedIn/Indeed/Glassdoor/Google Jobs multi-region scraping enabled alongside the 18 direct ATS/feed sources.

## Retrospective #8 — Retrospective Hardening, Search Tuning & Cooldown Controls (2026-12-02)

### What Was Implemented
- **Queued Overflow Carry-Over & 24h Stale Sweep (`repository.py`, `runner.py`):** All qualified roles are now persisted as `'queued'` and pulled in priority order (`fit_score DESC, created_at ASC`) up to `max_alerts_per_digest` per hourly digest, preventing silent drops on busy runs or failed Telegram deliveries, with a 24h stale-queued sweep in `cleanup_expired_records()`.
- **Fail-Closed `/trigger` Auth (`worker/main.py`):** Empty `WORKER_TRIGGER_SECRET` now returns HTTP `403` instead of accepting unauthenticated requests on loopback.
- **Accurate `funnel_stats.scraped` (`runner.py`):** Increments `scraped` strictly by evaluated jobs (`pre_filtered_out + len(triaged_pairs)`) so jobs deferred by `max_triage_per_cycle` aren't re-counted every hour.
- **Feed Size Guard & JobSpy Diagnostics (`feeds.py`, `jobspy_runner.py`):** Enforces a 2 MB RSS XML cap before parsing and emits a per-site summary line to stderr in JobSpy.
- **Prior Search Tuning & Mute/Cooldown Controls:** Added `compute_priority_score` (token-boundary boost for Angular, UI/UX Developer, and hands-on n8n automation without company-name inflation), `muted_companies` Neon table, `/mute`, `/unmute`, `/muted`, and automatic 90-day mute after 2 applications per company.

### Verification
- **Pytest:** `24/24` passed in `0.20s` (including fail-closed `/trigger`, AST SQL check, oversized RSS isolation, mute matching, and priority scoring).
- **Dry-Run:** `sources ok=18 failed=0 | scraped=2054 unique=1963 passed_prefilter=367 | Peak RSS: 108.5 MB`.

## Retrospective #9 — Application Security Hardening (2026-12-02)

### Remediated Audit Findings
1. **SSRF Redirect & Streaming Cap (`llm/drafter.py`):** Replaced `follow_redirects=True` with manual per-hop redirect validation (`max_hops=3`) via `asyncio.to_thread(validate_public_http_url, ...)` before each request, plus streaming body reads capped at `512 KB`.
2. **Traceback Secret Redaction (`logging_setup.py`):** Added `SecretRedactingFormatter.format()` scrubbing the full rendered log line including chained tracebacks (`TELEGRAM_BOT_TOKEN` in URLs, `DATABASE_URL`, `GEMINI_API_KEY`).
3. **Complete Prompt Delimiter Escaping (`llm/prompts.py`):** Applied case-insensitive `_sanitize_untrusted()` across every untrusted field (`source`, `company`, `title`, `location`, `compensation`, `apply_url`, `description`) in both triage and draft prompts.
4. **Private-Chat Telegram Guard (`bot/middleware.py`):** Enforced `chat.id == ALLOWED_TELEGRAM_USER_ID` and `chat.type == "private"` whenever chat metadata is present, preventing group-chat leaks.
5. **PM2 Log Permissions (`ecosystem.config.cjs`):** Switched logs from world-writable `/tmp` to user-owned `0700` `$XDG_RUNTIME_DIR/job-blow-bot` (tmpfs) or `~/.pm2/logs`.
6. **Subprocess Env Allowlist (`sources/jobspy_adapter.py`):** Passed `_safe_subprocess_env()` to `create_subprocess_exec()` so DB/bot/Gemini secrets never enter `python-jobspy`.
7. **Input & File Hygiene:** Enforced `isdigit()` on Greenhouse `job_id` (`sources/ats.py`), `http`/`https` button URL checks (`bot/keyboards.py`), `readuntil(b"\r\n\r\n", limit=4096)` on `/trigger` (`worker/main.py`), `docs/resume.md` added to `.gitignore`, and local `.env` restricted to `0600`.

### Verification
- `node -c ecosystem.config.cjs` passed; `.env` verified `0600` (`-rw-------`).
- `.venv/bin/pytest -v`: **31/31** tests passed in `0.26s` (including 7 new security regression tests).
