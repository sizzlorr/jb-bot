# SPEC.md — Worldwide Remote Job Hunter & Telegram Co-Pilot

## 1. Context & Problem
Searching for global remote software engineering roles from Ukraine hits two roadblocks:
* Local boards (Djinni, DOU) cover only a narrow slice of international remote opportunities.
* Global boards (LinkedIn, Indeed, Glassdoor) bias results toward the user's Kyiv IP location and flood "Remote" filters with geo-fenced roles (e.g., "Remote – US Only" or "EU work permit required").

## 2. Target Architecture & Constraints
* **Host:** Raspberry Pi (`linux/arm64`), low memory footprint (`<250 MB` total). **Do not use headless browsers (Playwright/Puppeteer/Selenium).**
* **Process Management:** PM2 running two decoupled services:
  1. `job-worker`: Scheduled scraping/polling, deduplication, and AI triage.
  2. `job-bot`: Always-on Telegram bot handling notifications and user actions.
* **Database:** Neon Serverless PostgreSQL (must handle serverless cold starts and connection pooling gracefully).
* **Language:** Python 3.11+.

## 3. Functional Requirements

### A. Multi-Source Worldwide Ingestion (`job-worker`)
Aggregate remote software/AI engineering roles while bypassing Kyiv geo-locking:
1. **Direct Public ATS APIs:** Poll configurable target company boards directly (Greenhouse, Lever, Ashby, Workable).
2. **Global Remote Feeds:** Poll open remote-first JSON/RSS feeds (e.g., RemoteOK, We Work Remotely, Remotive, Himalayas).
3. **Multi-Region Board Scraping (`python-jobspy`):** Query LinkedIn, Indeed, Glassdoor, and Google Jobs across explicit global/remote regions (`Worldwide`, `Remote`, `European Union`, `United States`) with `is_remote=True`.
   * *Resilience requirement:* Isolate each source/board so rate limits or Cloudflare blocks on one source (such as Glassdoor or LinkedIn) log a warning without aborting the rest of the run.

### B. Deduplication & AI Geo-Eligibility Triage
1. **Deduplication:** Prevent duplicate alerts when the same role appears across multiple boards or repeated runs.
2. **Geo-Eligibility & Fit Scoring:** Evaluate each new job description with an LLM against the candidate's profile (`Ukraine / EET timezone, B2B/contractor eligible, no US/EU residency or work visa`).
   * Automatically reject roles with hidden geo-restrictions (e.g., "US residents only", "W2 only", "must reside in EU").
   * Score remaining roles (1–10) for stack/role fit, extract compensation and red flags, and notify only above a configurable score threshold.

### C. Telegram Interface & Semi-Automated Apply (`job-bot`)
Restrict access strictly to a single configured Telegram user ID.
1. **Job Alerts:** Send clean, scannable cards with fit score, geo-eligibility note, compensation, tech stack, concise summary, red flags, and direct apply link.
2. **Interactive Actions (Inline Buttons per Job):**
   * **Draft Application:** Generate a tailored cover letter/recruiter pitch and pre-filled answers to standard screening questions (contractor setup, timezone overlap, relevant experience) using the candidate's master resume file.
   * **Mark Applied / Ignore:** Update job tracking state in Neon Postgres and reflect status in the Telegram message.
3. **Management Commands:** Support manual on-demand scan triggering, basic funnel stats (scraped vs. geo-rejected vs. notified vs. applied), and adding new target ATS company slugs from chat.

## 4. Deliverables Expected from Agent
1. Create an implementation plan (designing the Neon DB schema, module structure, config format, and PM2 ecosystem config).
2. Implement the application with clean `.env.example` and starter config templates (`profile`, `companies`, `resume`).
3. Verify end-to-end execution with a dry/single worker run and working Telegram bot callbacks.