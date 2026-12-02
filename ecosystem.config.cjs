// PM2 Ecosystem Config for Raspberry Pi (linux/arm64)
// Combined memory ceiling: < 250 MB (job-worker < 145 MB, job-bot < 95 MB)
// Uses persistent user-owned ~/.pm2/logs (0700) so `pm2 resurrect` after reboot
// never fails on wiped /run/user directories. Pair with `pm2-logrotate`.

const fs = require("fs");
const os = require("os");
const path = require("path");

const logDir = path.join(os.homedir(), ".pm2", "logs");
fs.mkdirSync(logDir, { recursive: true, mode: 0o700 });

module.exports = {
  apps: [
    {
      name: "job-worker",
      script: ".venv/bin/python",
      args: "-m job_blow_bot.worker.main",
      cwd: __dirname,
      interpreter: "none",
      exec_mode: "fork",
      instances: 1,
      autorestart: true,
      watch: false,
      max_memory_restart: "145M",
      kill_timeout: 10000,
      exp_backoff_restart_delay: 5000,
      out_file: path.join(logDir, "job-worker-out.log"),
      error_file: path.join(logDir, "job-worker-err.log"),
      merge_logs: true,
      env: {
        PYTHONUNBUFFERED: "1",
      },
    },
    {
      name: "job-bot",
      script: ".venv/bin/python",
      args: "-m job_blow_bot.bot.main",
      cwd: __dirname,
      interpreter: "none",
      exec_mode: "fork",
      instances: 1,
      autorestart: true,
      watch: false,
      max_memory_restart: "95M",
      kill_timeout: 10000,
      exp_backoff_restart_delay: 5000,
      out_file: path.join(logDir, "job-bot-out.log"),
      error_file: path.join(logDir, "job-bot-err.log"),
      merge_logs: true,
      env: {
        PYTHONUNBUFFERED: "1",
      },
    },
  ],
};
