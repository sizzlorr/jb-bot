"""Neon Serverless PostgreSQL connection pool and schema initialization."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from urllib.parse import urlparse

import asyncpg

logger = logging.getLogger(__name__)

_SCHEMA_PATH = Path(__file__).with_name("schema.sql")


async def create_db_pool(
    database_url: str,
    min_size: int = 0,
    max_size: int = 3,
    connect_timeout: float = 15.0,
) -> asyncpg.Pool:
    """Create a Neon-safe asyncpg pool with PgBouncer & cold-start resilience."""
    parsed = urlparse(database_url)
    host = parsed.hostname or ""
    if host and "-pooler" not in host:
        logger.warning(
            "DATABASE_URL host does not appear to use Neon's '-pooler' endpoint; "
            "transaction pooling is recommended for serverless cold-start stability."
        )

    last_exc: Exception | None = None
    for attempt, delay in enumerate((0.0, 2.0, 4.0), start=1):
        if delay > 0:
            await asyncio.sleep(delay)
        try:
            pool = await asyncpg.create_pool(
                dsn=database_url,
                min_size=min_size,
                max_size=max_size,
                timeout=connect_timeout,
                command_timeout=30.0,
                statement_cache_size=0,  # Required for Neon PgBouncer transaction pooling
            )
            async with pool.acquire() as conn:
                await conn.execute("SELECT 1")
            return pool
        except Exception as exc:
            last_exc = exc
            logger.warning("Neon DB connect attempt %d/3 failed: %s", attempt, type(exc).__name__)

    raise RuntimeError("Failed to connect to Neon PostgreSQL after 3 attempts") from last_exc


async def ensure_schema(pool: asyncpg.Pool) -> None:
    """Apply idempotent DDL from schema.sql."""
    ddl = _SCHEMA_PATH.read_text(encoding="utf-8")
    async with pool.acquire() as conn:
        await conn.execute(ddl)
