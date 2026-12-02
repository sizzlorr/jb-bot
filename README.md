# Job Blow Bot — Worldwide Remote Job Hunter & Telegram Co-Pilot

Self-hosted remote engineering job aggregator, geo-eligibility filter, and Telegram application co-pilot built for low-memory **Raspberry Pi (`linux/arm64`)**, backed by **Neon Serverless PostgreSQL**, **Google Gemini Free Plan**, and **PM2**.

## Key Features
- **Multi-Source Worldwide Ingestion (`job-worker`):** Polls direct public ATS boards (Greenhouse, Lever, Ashby, Workable), global remote feeds (RemoteOK, We Work Remotely, Remotive, Himalayas), and optional subprocess-isolated `python-jobspy` without headless browsers.
- **Two-Stage Funnel & Gemini Free-Plan Protection:** Deduplicates cross-board roles, filters keywords and hard geo-restrictions deterministically first, then scores fit (`1–10`) and geo-eligibility (`Ukraine / EET, B2B contractor`) using `gemini-3.5-flash-lite` with RPM/RPD quota guards.
- **1-Hour Telegram Digest & Co-Pilot (`job-bot`):** Sends hourly scannable collections to a single authorized `ALLOWED_TELEGRAM_USER_ID`, prunes un-applied jobs from Neon after an 8-hour TTL while preserving `applied` tracking and `funnel_stats`, and drafts tailored cover letters + screening answers on demand (`gemini-3.5-flash`) even after the 8h DB TTL expires.
- **Ultra-Low Memory Footprint:** ~42.5 MB `job-bot` + ~104 MB peak `job-worker` (combined <160 MB, comfortably under the 250 MB Pi ceiling).

## Telegram Bot Commands & Actions
All updates are strictly restricted to `ALLOWED_TELEGRAM_USER_ID`.

### Slash Commands
| Command | Description |
| :--- | :--- |
| `/start`, `/help` | Show command reference and retention summary |
| `/scan` | Wake `job-worker` immediately for an on-demand worldwide scan |
| `/stats` | Show Today / Last 7 Days / All-Time funnel stats (UTC) |
| `/companies` | List all active tracked ATS company boards |
| `/add_company <provider> <slug>` | Verify and add a `greenhouse`, `lever`, `ashby`, or `workable` board (e.g. `/add_company ashby n8n`) |
| `/remove_company <provider> <slug>` | Disable an active ATS company board |
| `/mute <company\|domain> [days\|forever]` | Pause scraping/alerts for a company or domain (default `90` days; e.g. `/mute elevenlabs 90`) |
| `/unmute <company\|domain>` | Remove a DB mute and resume searching that company/domain |
| `/muted` | List active DB and `config/profile.yaml` company/domain mutes |

### Inline Digest & Job Card Buttons
- **`#N Company · Score/10`** — Expands a full job card with action buttons (still works after the 8h DB TTL using the Telegram link).
- **`📝 Draft Application`** — Fetches the live job posting (or stored summary) and generates a tailored pitch + B2B/EET screening answers via `gemini-3.5-flash` using `docs/resume.md`.
- **`🔗 Apply`** — Opens the direct apply link.
- **`Mark Applied`** — Marks the role applied in Neon and automatically mutes the company for `90` days after `2` applications within `90` days (configurable in `config/profile.yaml`).
- **`Ignore`** — Marks the role ignored in Neon and updates `funnel_stats`.

## Documentation
- [SPEC.md](docs/SPEC.md) — Functional requirements and architecture constraints
- [AGENT.md](AGENT.md) — Engineering, security, and performance rules
- [DEPLOY_PI.md](docs/DEPLOY_PI.md) — Step-by-step Raspberry Pi deployment guide (safe alongside existing PM2 bots)
- [IMPLEMENTATION_PLAN.md](docs/IMPLEMENTATION_PLAN.md) — Milestone checklist
- [RETROSPECTIVE.md](docs/RETROSPECTIVE.md) — Engineering retrospectives across every milestone

## Quick Start (Local)
```bash
uv sync --dev
cp .env.example .env
# Fill in .env and docs/resume.md
.venv/bin/pytest -v
.venv/bin/python -m job_blow_bot.worker.main --once
.venv/bin/python -m job_blow_bot.bot.main
```
