"""Worker CLI, 1-hour scheduler, and authenticated localhost trigger server."""

from __future__ import annotations

import argparse
import asyncio
import hmac
import logging
import resource
import signal
import sys

from job_blow_bot.config import Settings
from job_blow_bot.logging_setup import setup_logging
from job_blow_bot.worker.runner import run_scan_cycle

logger = logging.getLogger(__name__)


def get_peak_rss_mb() -> float:
    """Return process max RSS in megabytes (handles macOS bytes vs Linux KB)."""
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    if sys.platform == "darwin":
        return rss / (1024 * 1024)
    return rss / 1024


async def start_trigger_server(
    host: str,
    port: int,
    secret: str,
    wake_event: asyncio.Event,
) -> asyncio.AbstractServer:
    """Start a tiny localhost-only HTTP trigger endpoint for /scan from job-bot."""

    async def _handle_conn(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            try:
                raw = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=3.0)
            except asyncio.IncompleteReadError as exc:
                raw = exc.partial
            except asyncio.LimitOverrunError:
                writer.write(b"HTTP/1.1 413 Payload Too Large\r\nContent-Length: 17\r\n\r\nPayload Too Large")
                await writer.drain()
                return

            text = raw.decode("utf-8", errors="ignore")
            lines = text.splitlines()
            request_line = lines[0] if lines else ""
            headers: dict[str, str] = {}
            for line in lines[1:]:
                if ":" in line:
                    k, v = line.split(":", 1)
                    headers[k.strip().lower()] = v.strip()

            if not request_line.startswith("POST /trigger"):
                writer.write(b"HTTP/1.1 404 Not Found\r\nContent-Length: 9\r\n\r\nNot Found")
                await writer.drain()
                return

            provided = headers.get("x-trigger-secret", "")
            if not secret or not hmac.compare_digest(provided, secret):
                writer.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 9\r\n\r\nForbidden")
                await writer.drain()
                return

            wake_event.set()
            writer.write(b"HTTP/1.1 202 Accepted\r\nContent-Length: 8\r\n\r\nAccepted")
            await writer.drain()
        except Exception:
            pass
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass

    server = await asyncio.start_server(_handle_conn, host=host, port=port, limit=4096)
    logger.info("Worker trigger server listening on http://%s:%d/trigger", host, port)
    return server


async def _run_daemon(settings: Settings) -> None:
    settings.require_worker_secrets()
    if not settings.worker_trigger_secret:
        logger.warning(
            "WORKER_TRIGGER_SECRET is empty; /trigger will reject all requests (403) until set in .env."
        )

    stop_event = asyncio.Event()
    wake_event = asyncio.Event()
    scan_lock = asyncio.Lock()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass

    server = await start_trigger_server(
        settings.worker_trigger_host,
        settings.worker_trigger_port,
        settings.worker_trigger_secret,
        wake_event,
    )

    interval_seconds = settings.scan_interval_minutes * 60
    manual_trigger = False
    try:
        while not stop_event.is_set():
            async with scan_lock:
                try:
                    await run_scan_cycle(
                        settings, dry_run=False, notify_if_empty=manual_trigger
                    )
                except Exception as exc:
                    logger.exception("Worker cycle failed unexpectedly: %s", exc)
            manual_trigger = False
            wake_event.clear()

            wait_stop = asyncio.create_task(stop_event.wait())
            wait_wake = asyncio.create_task(wake_event.wait())
            done, pending = await asyncio.wait(
                {wait_stop, wait_wake},
                timeout=interval_seconds,
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in pending:
                task.cancel()
            if wake_event.is_set() and not stop_event.is_set():
                manual_trigger = True
                logger.info("On-demand /scan trigger received; starting cycle.")
    finally:
        server.close()
        await server.wait_closed()
        logger.info("job-worker stopped cleanly.")


def cli() -> int:
    parser = argparse.ArgumentParser(description="Job Blow Bot Worker")
    parser.add_argument("--once", action="store_true", help="Run one scan cycle and exit.")
    parser.add_argument("--dry-run", action="store_true", help="Scrape, dedup, and pre-filter without DB/LLM/Telegram.")
    args = parser.parse_args()

    settings = Settings()
    setup_logging(
        settings.log_level,
        secrets=(
            settings.database_url,
            settings.telegram_bot_token,
            settings.gemini_api_key,
            settings.worker_trigger_secret,
        ),
    )

    if args.once or args.dry_run:
        asyncio.run(run_scan_cycle(settings, dry_run=args.dry_run))
        logger.info("Peak RSS memory: %.1f MB", get_peak_rss_mb())
        return 0

    asyncio.run(_run_daemon(settings))
    return 0


if __name__ == "__main__":
    raise SystemExit(cli())
