
**Senior Software Engineer | TypeScript | AI Integrations & n8n Automation**  
Kyiv, Ukraine 

---

## Professional Summary
Software Engineer with 8+ years of experience building scalable enterprise web applications, full-stack TypeScript/Python/.NET systems, and production AI integrations. Combines deep software architecture and testing discipline with agentic software engineering to build production agentic applications, deterministic workflow automations, and local/sovereign AI pipelines.

---

## Core Skills & Technologies
* **AI & LLM Engineering:** Agentic Applications, Agentic Software Engineering (Claude Code, Antigravity, GitHub Copilot, standardized AI Agents/Skills), Local & Sovereign AI (LM Studio, self-hosted Docker/ARM64 deployments, OpenRouter), LangGraph, Google Gemini (Live & Flash/Pro), Anthropic Claude API, OpenAI-Compatible APIs, Hybrid RAG, MCP
* **Databases & DevOps:** PostgreSQL, pgvector, SQL Server, MongoDB, Redis, Docker (Linux/ARM64), Git / GitHub Actions CI/CD, Google Cloud Run, Nginx, Cloudflare Tunnel, Automated Testing (Vitest, Pytest)
* **Frontend & UI Architecture:** Angular (RxJS, NgRx, Signals), React 19, TypeScript, SCSS, Tailwind CSS, Web Audio API (AudioWorklet), React Flow (`@xyflow/react`), Recharts, Chrome Extension APIs
* **Workflow & AI Automation:** n8n, REST APIs, JSON, Schema Validation (Zod/Pydantic), Prompt Engineering, Structured Outputs, Guardrails & SSRF/Prompt-Injection Hardening
* **Integrations, Bots & Scripting:** JavaScript / TypeScript (Node.js 22), Python 3.12 (FastAPI), Telegram Bot API (Inline Keyboards, Webhooks, PM2), Google Workspace / Sheets API, CRM & ERP REST Integrations, Playwright / CDP Browser Automation

---

## Work Experience

### Trinetix | Full-Stack Developer
*October 2022 – November 2026*
* Applied agentic software engineering practices—designing standardized AI Agents, Tasks, and reusable prompt skills aligned with project styleguides (plus team onboarding documentation) to accelerate feature implementation, refactoring, and delivery workflows.
* Architected and shipped an end-to-end B2B Chrome extension used by thousands of users to build and run interactive guide tours across complex web applications, solving cross-context messaging (admin, client, and target sites) and dynamic custom CSS injection via Chrome APIs.
* Built and maintained enterprise Angular applications within a 10-person frontend team using TypeScript, NgRx, and Angular Signals, increasing frontend unit test coverage from <15% to 80%.
* Delivered backend features, service updates, and SQL Server query optimizations in .NET services utilizing AI-accelerated workflows, while resolving runtime performance bottlenecks and state-management bugs.

### Otalio GmbH | Front-End Developer
*February 2021 – October 2022*
* Developed user-facing features for enterprise Angular applications, refactored legacy modules, and led peer code reviews to improve maintainability.
* Implemented reactive programming patterns with RxJS to manage complex asynchronous data streams and resolve production defects.

### Aitheon | Front-End Developer
*May 2019 – February 2021*
* Built modular interfaces for Messenger, Web-Chat, and Task Runner web apps and created a reusable UI component library (SCSS, BEM, Atomic Design) alongside UX/UI designers.
* Contributed to Node.js and MongoDB backend API tasks and documented REST endpoints with Swagger.

### Earlier Experience | Junior Front-End Developer & HTML Coder (Hotelfriend, STUDY.UA)
*October 2014 – May 2019*
* Developed responsive Angular/Yii2 web interfaces, cross-client HTML email templates, dynamic PDF generation (mPDF), and cross-browser UI components for travel and education platforms.

---

## AI Automation & Engineering Portfolio

### B2B Inbound Sales & CRM Qualification Pipeline | Production n8n Automation
*Tech: n8n v2 (Docker, PostgreSQL, Redis Queue Mode), JavaScript, Google Gemini API, Google Sheets API, Telegram Bot API, REST Webhooks* | [GitHub](https://github.com/sizzlorr)
* **Problem:** Manual triage of inbound B2B inquiries causes slow response times, duplicate CRM records, and sales reps wasting hours on low-fit or spam requests.
* **Solution:** Built an end-to-end automated qualification pipeline in self-hosted n8n with instant asynchronous webhook ingestion (`202 Accepted`), SHA-256 idempotency deduplication, non-blocking company-domain enrichment, and structured BANT lead scoring (Budget, Authority, Need, Timeline).
* **Business Control & Impact:** Replaced blind LLM decisions with deterministic JavaScript guardrails (separating corporate leads from free-email inquiries, blocking SSRF and prompt-injection payloads), auto-creating CRM deals, and delivering interactive Telegram action cards (Claim Lead) to sales managers—eliminating duplicates and compressing lead-to-contact triage from ~20 minutes to <5 seconds.

### AI Voice-to-CRM Operator & Browser Workflow Agent
*Tech: Node.js 22, TypeScript 6, Google Gemini Live API, Playwright, Chrome DevTools Protocol (CDP), WebSockets, Web Audio API, Google Cloud Run* | [GitHub](https://github.com/sizzlorr)
* **Problem:** Sales and operations staff lose hours daily manually clicking through multi-step legacy CRM interfaces without modern APIs and updating deal statuses after calls.
* **Solution:** Engineered a real-time voice-driven browser automation agent capable of navigating enterprise CRM interfaces, executing multi-step operational workflows, and filling forms via natural voice commands with live visual screencasting.
* **Reliability:** Implemented deterministic state locking (abort-safe FIFO `AsyncMutex`), hardware-echo-preserving `AudioWorklet` resampling, and 41 automated tests to guarantee zero corrupted form submissions on user interruption.

### Automated E-Commerce Monitoring & Logistics Tracking Bot (Production)
*Tech: Node.js, TypeScript, PostgreSQL, Chromium, Raspberry Pi, PM2* | [GitHub](https://github.com/sizzlorr)
* **Problem:** Manual tracking of supplier/marketplace listings and multi-carrier parcel statuses across dozens of shipments is error-prone and reactive.
* **Solution:** Deployed a self-hosted Telegram automation service featuring scheduled priority-based scraping, configurable active hours, request spacing, rate-limit backoff, and per-user tracking dashboards.
* **Impact:** Delivers proactive status-change alerts and formatted delivery timelines 24/7 with automatic crash recovery and fallback state preservation during external API downtime.

### EcoLensAI | Stateful AI Sustainability Copilot & Live Agent Visualizer
*Tech: Python 3.12, FastAPI, LangGraph, React 19, TypeScript, React Flow, PostgreSQL / pgvector, Docker (ARM64)* | [GitHub](https://github.com/sizzlorr)
* **Problem:** Complex ESG/sustainability assessments require combining unstructured PDF reports with deterministic lifecycle metrics while keeping AI reasoning auditable.
* **Solution:** Architected a stateful agentic application powered by a 7-node LangGraph agent with two-track Hybrid RAG (`pgvector` HNSW + PostgreSQL FTS RRF), SQL LCA metrics, SSRF-gated MCP tools, and a live 9-node React Flow execution visualizer.
* **Reliability & Edge Deployment:** Implemented Gemini/OpenRouter mid-stream fallback, Argon2id/JWT auth, hardened ARM64 Docker deployment (~159 MiB RAM), and 116 automated tests (`pytest` + Vitest).

### Modeler's Toolbox | AI-Powered Full-Stack Toolkit
*Tech: Angular, ASP.NET Core / .NET 10, PostgreSQL, pgvector, Docker* | [GitHub](https://github.com/sizzlorr)
* **Solution & Verification:** Built ProofDesk—a local and sovereign AI PDF/text ingestion and hybrid search assistant with exact-quote source validation and a secondary verification model to reject unsupported drafts—alongside an inventory tracker and local/hosted LLM routing (LM Studio / OpenRouter).

---

## Education & Languages
* **National Aviation University** — Degree in Ecology and Environmental Protection
* **Languages:** Ukrainian (Native), English (Upper-Intermediate)