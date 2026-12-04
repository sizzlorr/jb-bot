"""Tests for digest formatting, callback validation, TTL entity recovery, SQL safety, and worker trigger."""

from __future__ import annotations

import asyncio
import inspect
from pathlib import Path
from uuid import UUID

import httpx
import pytest

from job_blow_bot.bot.handlers import parse_callback_payload, recover_job_from_message
from job_blow_bot.db import repository
from job_blow_bot.models import NotifiedJob
from job_blow_bot.pipeline.digest import (
    format_digest_chunks,
    send_digest_to_telegram,
    send_text_to_telegram,
)
from job_blow_bot.worker.main import start_trigger_server


def _sample_job(idx: int) -> NotifiedJob:
    return NotifiedJob(
        id=UUID(int=idx),
        dedup_hash=f"hash-{idx}",
        source="greenhouse:posthog",
        company=f"Company <{idx}>",
        title=f"Senior Python & AI Engineer #{idx}",
        apply_url=f"https://boards.greenhouse.io/company/jobs/{idx}",
        fit_score=9,
        geo_note="Worldwide remote, B2B ok",
        compensation="$140k-$170k",
        tech_stack=["Python", "PostgreSQL", "FastAPI"],
        summary="Build distributed AI systems <script>alert(1)</script>.",
        red_flags=["Fast-paced startup"],
    )


def test_digest_chunking_and_html_escaping() -> None:
    jobs = [_sample_job(i) for i in range(1, 25)]
    chunks = format_digest_chunks(jobs, window_label="1h")
    assert len(chunks) >= 2
    covered_ids = set()
    for text, items in chunks:
        assert len(text) <= 3950
        assert "<script>" not in text
        assert "&lt;script&gt;" in text
        for _, job in items:
            covered_ids.add(job.id)
    assert len(covered_ids) == 24


@pytest.mark.asyncio
async def test_send_digest_to_telegram_mocked() -> None:
    jobs = [_sample_job(1), _sample_job(2)]
    calls: list[dict] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        import json

        calls.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 777}})

    transport = httpx.MockTransport(_handler)
    async with httpx.AsyncClient(transport=transport) as client:
        delivered = await send_digest_to_telegram(client, "123:tok", 42, jobs)

    assert len(delivered) == 1
    job_ids, msg_id = delivered[0]
    assert msg_id == 777
    assert len(job_ids) == 2
    assert len(calls[0]["reply_markup"]["inline_keyboard"][0]) == 2


@pytest.mark.asyncio
async def test_send_digest_retries_on_connect_error() -> None:
    jobs = [_sample_job(1)]
    attempts = 0

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise httpx.ConnectError("transient TLS failure", request=request)
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 888}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
        delivered = await send_digest_to_telegram(client, "123:tok", 42, jobs)

    assert attempts == 2
    assert delivered[0][1] == 888


@pytest.mark.asyncio
async def test_send_text_to_telegram_retries() -> None:
    attempts = 0
    sent_texts: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        import json

        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise httpx.ConnectError("transient TLS failure", request=request)
        sent_texts.append(json.loads(request.content.decode("utf-8"))["text"])
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 999}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
        msg_id = await send_text_to_telegram(client, "123:tok", 42, "Scan done: 0 matches.")

    assert attempts == 2
    assert msg_id == 999
    assert sent_texts == ["Scan done: 0 matches."]


def test_callback_validation_and_expired_ttl_entity_recovery() -> None:
    uid_hex = "0123456789abcdef0123456789abcdef"
    parsed = parse_callback_payload(f"draft:{uid_hex}:2")
    assert parsed == ("draft", UUID(hex=uid_hex), 2)
    assert parse_callback_payload("drop_table:123") is None
    assert parse_callback_payload(f"open:{uid_hex}:999") is None
    assert parse_callback_payload("apply:not-a-uuid") is None

    text = "#1 Senior Python Engineer @ Acme\n#2 Staff AI Engineer @ PostHog"
    msg = {
        "message_id": 10,
        "chat": {"id": 42, "type": "private"},
        "text": text,
        "entities": [
            {
                "type": "text_link",
                "offset": 3,
                "length": len("Senior Python Engineer @ Acme"),
                "url": "https://8.8.8.8/acme",
            },
            {
                "type": "text_link",
                "offset": text.index("Staff AI Engineer @ PostHog"),
                "length": len("Staff AI Engineer @ PostHog"),
                "url": "https://1.1.1.1/posthog",
            },
        ],
    }
    recovered = recover_job_from_message(msg, idx=2)
    assert recovered == ("Staff AI Engineer", "PostHog", "https://1.1.1.1/posthog")


@pytest.mark.asyncio
async def test_worker_trigger_server_auth() -> None:
    wake_event = asyncio.Event()
    server = await start_trigger_server("127.0.0.1", 0, "top-secret-hex", wake_event)
    port = server.sockets[0].getsockname()[1]
    try:
        async with httpx.AsyncClient() as client:
            bad = await client.post(
                f"http://127.0.0.1:{port}/trigger",
                headers={"X-Trigger-Secret": "wrong"},
            )
            assert bad.status_code == 403
            assert not wake_event.is_set()

            good = await client.post(
                f"http://127.0.0.1:{port}/trigger",
                headers={"X-Trigger-Secret": "top-secret-hex"},
            )
            assert good.status_code == 202
            assert wake_event.is_set()
    finally:
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_worker_trigger_fails_closed_when_secret_empty() -> None:
    wake_event = asyncio.Event()
    server = await start_trigger_server("127.0.0.1", 0, "", wake_event)
    port = server.sockets[0].getsockname()[1]
    try:
        async with httpx.AsyncClient() as client:
            resp = await client.post(
                f"http://127.0.0.1:{port}/trigger",
                headers={"X-Trigger-Secret": ""},
            )
            assert resp.status_code == 403
            assert not wake_event.is_set()
    finally:
        server.close()
        await server.wait_closed()


def test_repository_uses_parameterized_sql_and_8h_ttl() -> None:
    import ast

    src = inspect.getsource(repository)
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr in {"execute", "executemany", "fetch", "fetchrow", "fetchval"}:
                assert node.args, "SQL call missing query argument"
                assert isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str), (
                    "SQL query must be a static string literal, never interpolated"
                )
    assert "make_interval(hours => $1)" in src
    assert "status = 'queued'" in src
    assert "get_queued_jobs" in src
    assert "notified_retention_hours: int = 8" in src
    schema_sql = Path("src/job_blow_bot/db/schema.sql").read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS seen_jobs" in schema_sql
    assert "CREATE TABLE IF NOT EXISTS jobs" in schema_sql
    assert "CREATE TABLE IF NOT EXISTS funnel_stats" in schema_sql
    assert "CREATE TABLE IF NOT EXISTS ats_companies" in schema_sql
    assert "CREATE TABLE IF NOT EXISTS muted_companies" in schema_sql
    assert "CREATE TABLE IF NOT EXISTS scrape_audit" in schema_sql
    assert "record_scrape_audit" in src
    assert "list_recent_scrapes" in src


@pytest.mark.asyncio
async def test_mute_commands_and_auto_cooldown() -> None:
    import datetime
    from unittest.mock import AsyncMock
    from job_blow_bot.bot.handlers import BotDeps, handle_update
    from job_blow_bot.bot.middleware import SingleUserAuthGuard
    from job_blow_bot.config import Settings

    uid = 999999
    repo = AsyncMock()
    repo.mute_company.return_value = datetime.datetime(2027, 3, 2, tzinfo=datetime.timezone.utc)
    repo.unmute_company.return_value = True
    repo.list_active_mutes.return_value = [
        {"pattern": "elevenlabs", "muted_until": datetime.datetime(2027, 3, 2, tzinfo=datetime.timezone.utc), "reason": "manual"}
    ]
    job = _sample_job(1)
    job.company = "ElevenLabs"
    job.status = "applied"
    repo.transition_job_status.return_value = (job, True)
    repo.count_recent_applications.return_value = 2

    tg = AsyncMock()
    deps = BotDeps(
        settings=Settings(allowed_telegram_user_id=uid),
        repo=repo,
        http_client=AsyncMock(),
        tg=tg,
        gemini=None,
        auth=SingleUserAuthGuard(uid),
    )

    def _msg_update(text: str) -> dict:
        return {
            "update_id": 1,
            "message": {"message_id": 1, "chat": {"id": uid}, "from": {"id": uid}, "text": text},
        }

    assert await handle_update(_msg_update("/mute elevenlabs 90"), deps) is True
    repo.mute_company.assert_awaited_with("elevenlabs", days=90, reason="manual")

    assert await handle_update(_msg_update("/muted"), deps) is True
    assert "elevenlabs" in tg.send_message.call_args_list[-1].args[1]

    assert await handle_update(_msg_update("/unmute elevenlabs"), deps) is True
    repo.unmute_company.assert_awaited_with("elevenlabs")

    # Simulate 2nd 'Mark Applied' triggering 90-day auto-mute
    cb_update = {
        "update_id": 2,
        "callback_query": {
            "id": "cb-apply",
            "from": {"id": uid},
            "message": {"message_id": 5, "chat": {"id": uid}},
            "data": f"apply:{job.id.hex}",
        },
    }
    assert await handle_update(cb_update, deps) is True
    repo.count_recent_applications.assert_awaited_with("elevenlabs", 90)
    assert repo.mute_company.await_count == 2
    assert "Auto-muted" in tg.send_message.call_args_list[-1].args[1]


def test_logging_formatter_redacts_tracebacks() -> None:
    import io
    import logging

    from job_blow_bot.logging_setup import SecretRedactingFormatter

    buf = io.StringIO()
    handler = logging.StreamHandler(buf)
    token = "123456:ABCDEF_SECRET_BOT_TOKEN_XYZ"
    db_url = "postgresql://user:supersecret@ep-demo-pooler.neon.tech/neondb"
    handler.setFormatter(SecretRedactingFormatter("%(message)s", secrets=(token, db_url)))

    logger = logging.getLogger("test.redaction")
    logger.handlers = [handler]
    logger.setLevel(logging.ERROR)
    logger.propagate = False

    try:
        raise RuntimeError(
            f"HTTP error on https://api.telegram.org/bot{token}/getUpdates and {db_url}"
        )
    except RuntimeError:
        logger.exception("Unhandled failure")

    output = buf.getvalue()
    assert token not in output
    assert "supersecret" not in output
    assert "[REDACTED]" in output


def test_keyboard_rejects_non_http_apply_url() -> None:
    from job_blow_bot.bot.keyboards import expired_card_keyboard, job_card_keyboard

    uid_hex = "0123456789abcdef0123456789abcdef"
    card_kb = job_card_keyboard(uid_hex, "javascript:alert(1)", status="notified", idx=1)
    exp_kb = expired_card_keyboard(uid_hex, "file:///etc/passwd", idx=1)

    assert all("url" not in btn for row in card_kb["inline_keyboard"] for btn in row)
    assert all("url" not in btn for row in exp_kb["inline_keyboard"] for btn in row)


def test_recent_command_parsing_and_formatting() -> None:
    from job_blow_bot.bot.handlers import parse_recent_args

    assert parse_recent_args(["/recent"]) == ("all", 15)
    assert parse_recent_args(["/recent", "20"]) == ("all", 20)
    assert parse_recent_args(["/recent", "geo"]) == ("geo_rejected", 15)
    assert parse_recent_args(["/recent", "triaged", "50"]) == ("triaged", 30)
    assert parse_recent_args(["/recent", "low", "5"]) == ("low_score", 5)
    assert parse_recent_args(["/recent", "prefilter"]) == ("pre_filtered", 15)
    assert parse_recent_args(["/recent", "qualified", "0"]) == ("qualified", 1)
    assert parse_recent_args(["/recent", "bogus"]) is None
    assert parse_recent_args(["/recent", "geo", "abc"]) is None


@pytest.mark.asyncio
async def test_recent_telegram_command_and_escaping() -> None:
    import datetime
    from unittest.mock import AsyncMock
    from job_blow_bot.bot.handlers import BotDeps, handle_update
    from job_blow_bot.bot.middleware import SingleUserAuthGuard
    from job_blow_bot.config import Settings
    from job_blow_bot.models import ScrapeAuditEntry

    uid = 999999
    repo = AsyncMock()
    repo.list_recent_scrapes.return_value = [
        ScrapeAuditEntry(
            source="remoteok",
            company="Acme <Corp>",
            title="Angular <script>alert(1)</script> Dev",
            location="Worldwide",
            apply_url="https://example.com/jobs/1",
            outcome="qualified",
            fit_score=9,
            reason="Worldwide B2B ok <script>x</script>",
            scraped_at=datetime.datetime(2026, 12, 4, 14, 5, tzinfo=datetime.timezone.utc),
        ),
        ScrapeAuditEntry(
            source="jobspy:indeed",
            company="BadUrlCo",
            title="UI/UX Engineer",
            location="Remote, USA",
            apply_url="javascript:alert(1)",
            outcome="geo_rejected",
            fit_score=7,
            reason="Requires US residency",
        ),
    ]
    repo.get_recent_scrape_summary.return_value = {
        "pre_filtered": 12,
        "geo_rejected": 3,
        "low_score": 2,
        "qualified": 1,
    }

    tg = AsyncMock()
    deps = BotDeps(
        settings=Settings(allowed_telegram_user_id=uid),
        repo=repo,
        http_client=AsyncMock(),
        tg=tg,
        gemini=None,
        auth=SingleUserAuthGuard(uid),
    )

    msg = {
        "update_id": 10,
        "message": {
            "message_id": 10,
            "chat": {"id": uid},
            "from": {"id": uid},
            "text": "/recent triaged 10",
        },
    }
    assert await handle_update(msg, deps) is True
    repo.list_recent_scrapes.assert_awaited_with(outcome_filter="triaged", limit=10)
    sent = tg.send_message.call_args_list[-1].args[1]
    assert "<script>" not in sent
    assert "&lt;script&gt;" in sent
    assert "javascript:alert(1)" not in sent
    assert "https://example.com/jobs/1" in sent
    assert "14:05 UTC" in sent

    bad_msg = {
        "update_id": 11,
        "message": {
            "message_id": 11,
            "chat": {"id": uid},
            "from": {"id": uid},
            "text": "/recent invalid",
        },
    }
    assert await handle_update(bad_msg, deps) is True
    usage_text = tg.send_message.call_args_list[-1].args[1]
    assert "Usage:" in usage_text
