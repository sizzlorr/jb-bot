// PM2 Ecosystem Config for Raspberry Pi (linux/arm64)
// Combined memory ceiling: < 250 MB (job-worker < 145 MB, job-bot < 95 MB)
// Tip: install pm2-logrotate (`pm2 install pm2-logrotate`) or keep logs in /tmp (tmpfs)
// to protect the Pi SD card from continuous disk writes.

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
      out_file: "/tmp/pm2-job-worker-out.log",
      error_file: "/tmp/pm2-job-worker-err.log",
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
      out_file: "/tmp/pm2-job-bot-out.log",
      error_file: "/tmp/pm2-job-bot-err.log",
      merge_logs: true,
      env: {
        PYTHONUNBUFFERED: "1",
      },
    },
  ],
};
