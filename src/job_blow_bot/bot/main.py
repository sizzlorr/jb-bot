"""Always-on Telegram bot long-polling runner with strict auth and clean shutdown."""

from __future__ import annotations

import asyncio
import logging
import signal

import httpx

from job_blow_bot.bot.handlers import BotDeps, spawn_update_task
from job_blow_bot.bot.middleware import SingleUserAuthGuard
from job_blow_bot.bot.telegram_api import TelegramClient
from job_blow_bot.config import Settings
from job_blow_bot.db.pool import create_db_pool, ensure_schema
from job_blow_bot.db.repository import JobRepository
from job_blow_bot.llm.gemini import GeminiClient
from job_blow_bot.logging_setup import setup_logging
from job_blow_bot.sources.base import DEFAULT_HEADERS

logger = logging.getLogger(__name__)


async def run_bot(settings: Settings) -> None:
    """Run lightweight async Telegram long-polling with Neon pooling and SIGINT/SIGTERM cleanup."""
    settings.require_bot_secrets()

    pool = await create_db_pool(
        settings.database_url, min_size=0, max_size=3, connect_timeout=15.0
    )
    await ensure_schema(pool)
    repo = JobRepository(pool)

    tg_transport = httpx.AsyncHTTPTransport(local_address="0.0.0.0", retries=2)
    http_client = httpx.AsyncClient(
        headers=DEFAULT_HEADERS,
        transport=tg_transport,
        timeout=45.0,
        follow_redirects=True,
    )
    tg = TelegramClient(http_client, settings.telegram_bot_token)
    gemini = (
        GeminiClient(
            http_client,
            api_key=settings.gemini_api_key,
            rpm_limit=settings.llm_rpm_limit,
            max_concurrency=settings.llm_max_concurrency,
        )
        if settings.gemini_api_key
        else None
    )
    deps = BotDeps(
        settings=settings,
        repo=repo,
        http_client=http_client,
        tg=tg,
        gemini=gemini,
        auth=SingleUserAuthGuard(settings.allowed_telegram_user_id),
    )

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass

    active_tasks: set[asyncio.Task[bool]] = set()
    offset: int | None = None
    logger.info("job-bot listening for Telegram user_id=%d", settings.allowed_telegram_user_id)

    try:
        while not stop_event.is_set():
            try:
                poll_task = asyncio.create_task(tg.get_updates(offset=offset, timeout=30))
                stop_task = asyncio.create_task(stop_event.wait())
                done, pending = await asyncio.wait(
                    {poll_task, stop_task},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for t in pending:
                    t.cancel()
                if stop_event.is_set():
                    break
                updates = poll_task.result()
                for update in updates:
                    offset = int(update["update_id"]) + 1
                    spawn_update_task(update, deps, active_tasks)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.warning("Telegram poll error (%s); retrying in 3s", type(exc).__name__)
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=3.0)
                except asyncio.TimeoutError:
                    pass
    finally:
        if active_tasks:
            await asyncio.gather(*active_tasks, return_exceptions=True)
        await http_client.aclose()
        await pool.close()
        logger.info("job-bot stopped cleanly.")


def cli() -> int:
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
    try:
        asyncio.run(run_bot(settings))
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(cli())
