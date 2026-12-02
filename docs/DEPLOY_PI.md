# Deploying Job Blow Bot to Raspberry Pi (`linux/arm64`)

Guide for deploying **Job Blow Bot** (`job-bot` + `job-worker`) onto a Raspberry Pi **that is already running another bot under PM2**.

> **Coexistence Golden Rules**
> * **Never** run `pm2 delete all`, `pm2 stop all`, or `pm2 restart all` — always target `job-bot` and `job-worker` by name so your existing bot stays untouched.
> * Use a **dedicated** `TELEGRAM_BOT_TOKEN` (never share a token with your existing bot, or Telegram long-polling will fail with `409 Conflict`).
> * Keep `WORKER_TRIGGER_PORT` unique on `127.0.0.1` (default `8765`).

---

## 1. Pre-Flight Checks on the Raspberry Pi

SSH into your Raspberry Pi and verify there are no name, port, or memory conflicts with your existing bot:

```bash
# 1. Check existing PM2 process names (ensure none are named 'job-bot' or 'job-worker')
pm2 list

# 2. Check available RAM + swap (Job Blow Bot uses ~43 MB idle + ~104 MB worker peak)
free -h

# 3. Check localhost port 8765 is free for the /scan wakeup hook
ss -tlnp | grep 8765 || echo "Port 8765 is free"

# 4. Check XDG_RUNTIME_DIR (tmpfs) for user-owned 0700 PM2 logs
echo "Runtime log dir: ${XDG_RUNTIME_DIR:-~/.pm2/logs}"
df -h "${XDG_RUNTIME_DIR:-$HOME}"
```

* **If port `8765` is already used** by your other bot, pick another unused port (e.g., `8766`) and set `WORKER_TRIGGER_PORT=8766` in `.env` on the Pi.
* **If `XDG_RUNTIME_DIR` is not set** (logs fall back to `~/.pm2/logs` on SD card), install `pm2-logrotate` so logs don't fill your SD card:
  ```bash
  pm2 install pm2-logrotate
  pm2 set pm2-logrotate:max_size 5M
  pm2 set pm2-logrotate:retain 2
  ```

---

## 2. Install `uv` & Clone into a Separate Directory

Keep this project in its own directory (isolated `.venv`, `.env`, and configs):

```bash
# Install uv if not already installed
command -v uv >/dev/null || curl -LsSf https://astral.sh/uv/install.sh | sh
source ~/.local/bin/env 2>/dev/null || true

# Clone or copy project into its own folder
mkdir -p ~/projects
cd ~/projects
git clone <your-repo-url> job-blow-bot
cd job-blow-bot

# Install Python 3.12 and lean core dependencies (no dev tools needed on Pi)
uv python install 3.12
uv sync --no-dev
```

> **Tip on `python-jobspy` (LinkedIn / Indeed / Glassdoor / Google Jobs):**
> `uv sync --no-dev` intentionally skips `python-jobspy` (`pandas`/`numpy`) to keep RAM ultra-low alongside your existing bot. The 18 direct ATS + remote-first feeds already run cleanly without it.
> If you have enough free RAM (>250 MB spare) and want JobSpy enabled later, install it with:
> ```bash
> uv sync --no-dev --extra jobspy
> ```
> Otherwise set `JOBSPY_ENABLED=false` in `.env` on the Pi to silence the startup warning.

---

## 3. Copy `.env` and `docs/resume.md` Securely from Your Mac

Run these commands **from your Mac** inside the `job-blow-bot` project directory:

```bash
scp .env <pi-user>@<pi-host>:~/projects/job-blow-bot/.env
scp docs/resume.md <pi-user>@<pi-host>:~/projects/job-blow-bot/docs/resume.md
```

Then back **on the Raspberry Pi**, lock down `.env` permissions and verify Neon `-pooler` is used:

```bash
cd ~/projects/job-blow-bot
chmod 600 .env
grep -q -- "-pooler" .env && echo "Neon pooler URL OK" || echo "WARNING: Add -pooler to DATABASE_URL"
```

---

## 4. Dry-Run & Single-Cycle Verification on the Pi

Before registering in PM2, verify ARM64 execution and RAM usage on the Pi itself:

```bash
cd ~/projects/job-blow-bot

# 1. Dry-run (scrapes & pre-filters only; checks ARM64 RSS)
.venv/bin/python -m job_blow_bot.worker.main --once --dry-run

# 2. Live single-cycle check (connects to Neon, Gemini, and Telegram)
.venv/bin/python -m job_blow_bot.worker.main --once
```

Check the output for:
* `sources=18/18` (or healthy partial sources)
* `Peak RSS memory` well below `145 MB`

---

## 5. Start Alongside Your Existing PM2 Bot

Start **only** `ecosystem.config.cjs` — PM2 appends `job-worker` and `job-bot` to your existing process list without restarting your other bot:

```bash
cd ~/projects/job-blow-bot
pm2 start ecosystem.config.cjs

# Verify all 3 processes (existing bot + job-worker + job-bot) are online
pm2 list

# Persist the updated process list across Pi reboots
pm2 save
```

*(If you haven't set up PM2 boot autostart on this Pi before, run `pm2 startup` and follow the single printed `sudo` command. If your existing bot already auto-starts on boot, `pm2 save` is all you need.)*

### Verify in Telegram
1. Send `/help` and `/stats` to your bot (`@jb_job_blow_bot`).
2. Send `/scan` to verify `job-bot` wakes `job-worker` over `127.0.0.1:8765/trigger`.
3. Check memory on the Pi after 1–2 minutes:
   ```bash
   pm2 status
   free -h
   ```
   Expected idle RSS: `job-bot` ~40–50 MB (`max_memory_restart: '95M'`), `job-worker` ~40–55 MB idle / ~105 MB peak (`max_memory_restart: '145M'`).

---

## 6. Day-2 Operations (Safe for Multi-Bot Pis)

Always target `job-bot` and `job-worker` explicitly:

```bash
# View logs for Job Blow Bot only
pm2 logs job-bot job-worker --lines 50

# Update after editing config or pulling new code
cd ~/projects/job-blow-bot
git pull
uv sync --no-dev
pm2 restart job-bot job-worker

# Stop or remove ONLY Job Blow Bot (leaves your existing bot untouched)
pm2 stop job-bot job-worker
pm2 delete job-bot job-worker && pm2 save
```

---

## 7. Troubleshooting

| Symptom | Likely Cause | Fix |
| :--- | :--- | :--- |
| `409 Conflict` from Telegram | Another process is polling the same `TELEGRAM_BOT_TOKEN` | Create a separate bot via `@BotFather` or stop the duplicate local instance on your Mac |
| `/scan` says `Could not reach job-worker` | `WORKER_TRIGGER_PORT` collision or `job-worker` stopped | Check `pm2 logs job-worker` and `ss -tlnp \| grep 8765`; change `WORKER_TRIGGER_PORT` in `.env` and restart both `job-worker` and `job-bot` |
| `job-worker` restarts during JobSpy | `python-jobspy` (`pandas`/`numpy`) exceeded `145M` on Pi | Set `JOBSPY_ENABLED=false` in `.env` or reduce `jobspy.sites` / `results_wanted` in `config/profile.yaml` |
| Neon timeout on first query | 5-minute scale-to-zero cold start | Ensure `DATABASE_URL` uses the `-pooler` host; `pool.py` automatically retries 3× with backoff |
| Logs growing on SD card | `/tmp` is not mounted as `tmpfs` | Enable `pm2-logrotate` (`max_size 5M`, `retain 2`) as shown in Step 1 |
