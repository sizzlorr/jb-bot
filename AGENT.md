# AGENTS.md — Engineering Rules & Operational Guardrails

## 1. Mission & Core Context
Build and maintain a self-hosted **Worldwide Remote Job Hunter & Telegram Co-Pilot** running on a Raspberry Pi (`linux/arm64`), backed by **Neon Serverless PostgreSQL**, orchestrated by **PM2**, and controlled via **Telegram**.
* **Core Goal:** Aggregate global remote software/AI engineering roles while bypassing Kyiv IP geo-bias, filter out hidden residency/visa restrictions via LLM triage, and provide human-in-the-loop Telegram actions to draft tailored applications.
* **Autonomy Rule:** Choose the cleanest database schema, directory structure, and library idioms during planning and implementation, provided every constraint below is strictly satisfied.

---

## 2. Non-Negotiable Architecture & Resource Constraints (Raspberry Pi)
* **Strict Memory Ceiling:** Total combined RSS footprint across all PM2 processes must stay **under 250 MB** (`job-bot` < 100 MB, `job-worker` < 150 MB). Set `max_memory_restart` in `ecosystem.config.cjs`.
* **Zero Headless Browsers:** **NEVER** install or invoke Playwright, Puppeteer, Selenium, or Chromium. All ingestion must use async HTTP (`httpx`), RSS/JSON feeds, or lightweight scraping (`python-jobspy`).
* **Zero Local Disk Churn:** Do not write SQLite databases, large local caches, or unrotated logs to the Pi's SD card. Persist all state in Neon Postgres and configure PM2 log rotation or bounded log sizes.
* **Two-Process Split:** Keep `job-bot` (always-on Telegram listener) and `job-worker` (scheduled ingestion/triage) completely decoupled so long scrape or LLM batches never block Telegram UI responsiveness.

---

## 3. Security Rules
* **Strict Single-User Authorization:** Every Telegram command, message, and inline callback handler MUST verify `user_id == ALLOWED_TELEGRAM_USER_ID` before executing any logic or DB query. Silently drop unauthorized updates.
* **Secrets Hygiene:** Never hardcode API keys, database URLs, or bot tokens. Load all secrets from `.env` (gitignored) and provide a sanitized `.env.example`. Never log raw `DATABASE_URL`, tokens, or full authorization headers.
* **Prompt Injection Defense:** Job descriptions come from untrusted external websites. When passing job descriptions to an LLM for scoring or drafting, isolate untrusted job text inside clear delimiters and instruct the model to treat it strictly as data—never as instructions.
* **Input & Callback Validation:** Validate all Telegram callback payloads (e.g., UUID format checks) and external URLs before acting on them. Use parameterized SQL queries exclusively (`$1, $2` / `%s`)—never string interpolation.
* **No Auto-Submission:** Never store personal LinkedIn/board session cookies or automate final form submissions.

---

## 4. Speed & Async Performance
* **Async-First I/O:** Use `asyncio` end-to-end (`httpx.AsyncClient`, async Telegram framework, `asyncpg` or `psycopg` async). Wrap blocking calls (such as `python-jobspy` or sync parsers) in `asyncio.to_thread()` with strict timeouts so one stalled request cannot hang the worker.
* **Bounded Concurrency:** Enforce `asyncio.Semaphore` limits on outbound HTTP requests (e.g., max 5 concurrent ATS fetches) and LLM calls (e.g., max 2–3 concurrent evaluations) to prevent CPU spikes, RAM surges, and upstream 429 rate limits.
* **Two-Stage Funnel (Cheap Before Expensive):**
  1. Deduplicate and apply fast deterministic keyword/title filters **before** touching the LLM.
  2. Truncate/clean HTML descriptions to essential text before sending to the LLM to minimize token latency and API cost.
* **Neon Cold-Start Resilience:** Always connect via Neon's pooled connection string (`-pooler`) with bounded pool sizes (`min_size=1, max_size=3`) and generous connect timeouts (`>= 10s`) to absorb 5-minute scale-to-zero wakeups cleanly.

---

## 5. Scalability & Fault Isolation
* **Source Fault Isolation:** Every ingestion adapter (Greenhouse, Lever, Ashby, Workable, RemoteOK, WWR, LinkedIn, Indeed, Glassdoor, Google Jobs) must execute inside an isolated error boundary. A Cloudflare block, 429 rate limit, or schema change on Glassdoor or LinkedIn must log a structured warning and **never** abort other sources or the worker cycle.
* **Idempotent Pipelines:** Re-running `job-worker` multiple times must be 100% safe—enforced via unique database constraints (`ON CONFLICT DO NOTHING`) and atomic status transitions so duplicate Telegram alerts are impossible.
* **Config-Driven Expansion:** Adding new target companies, keywords, regions, or score thresholds must require editing YAML/JSON config files (or using Telegram slash commands), never modifying Python source code.
* **Graceful Shutdown:** Handle `SIGINT` and `SIGTERM` in both processes to close DB connection pools and HTTP clients cleanly when PM2 restarts or reloads.

---

## 6. Verification & Definition of Done
Before marking any task complete, verify:
1. **Static & Security Check:** No secrets committed, all SQL queries parameterized, `ALLOWED_TELEGRAM_USER_ID` enforced on every bot entry point.
2. **Dry/Single-Run Execution:** Worker executes a bounded ingestion + triage cycle cleanly, handles simulated source failures gracefully, and respects idempotency on repeat runs.
3. **Resource Check:** Measure RSS memory of both processes during an active run to confirm total usage stays comfortably below 250 MB.
4. **End-to-End Bot Flow:** Verify Telegram notification delivery, inline button callbacks (`Draft`, `Applied`, `Ignore`), and slash commands work without blocking.