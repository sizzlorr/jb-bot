"""Tests for strict single-user Telegram authorization guard."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from job_blow_bot.bot.handlers import BotDeps, handle_update
from job_blow_bot.bot.middleware import SingleUserAuthGuard
from job_blow_bot.config import Settings


def _make_message_update(user_id: int) -> dict:
    return {
        "update_id": 100,
        "message": {
            "message_id": 1,
            "chat": {"id": user_id, "type": "private"},
            "from": {"id": user_id, "is_bot": False, "first_name": "Tester"},
            "text": "/scan",
        },
    }


def _make_callback_update(user_id: int) -> dict:
    return {
        "update_id": 101,
        "callback_query": {
            "id": "cb-1",
            "from": {"id": user_id, "is_bot": False, "first_name": "Tester"},
            "data": "open:" + ("a" * 32) + ":1",
        },
    }


@pytest.mark.asyncio
async def test_unauthorized_updates_silently_dropped() -> None:
    guard = SingleUserAuthGuard(allowed_user_id=999999)
    repo = MagicMock()
    tg = AsyncMock()
    deps = BotDeps(
        settings=Settings(),
        repo=repo,
        http_client=AsyncMock(),
        tg=tg,
        gemini=None,
        auth=guard,
    )

    assert await handle_update(_make_message_update(123456), deps) is False
    assert await handle_update(_make_callback_update(123456), deps) is False
    assert await handle_update({"update_id": 102}, deps) is False
    tg.send_message.assert_not_awaited()
    tg.answer_callback_query.assert_not_awaited()


@pytest.mark.asyncio
async def test_authorized_user_allowed() -> None:
    guard = SingleUserAuthGuard(allowed_user_id=999999)
    repo = MagicMock()
    tg = AsyncMock()
    deps = BotDeps(
        settings=Settings(allowed_telegram_user_id=999999),
        repo=repo,
        http_client=AsyncMock(),
        tg=tg,
        gemini=None,
        auth=guard,
    )

    handled = await handle_update(
        {
            "update_id": 103,
            "message": {
                "message_id": 2,
                "chat": {"id": 999999, "type": "private"},
                "from": {"id": 999999, "is_bot": False, "first_name": "Owner"},
                "text": "/help",
            },
        },
        deps,
    )
    assert handled is True
    tg.send_message.assert_awaited_once()


@pytest.mark.asyncio
async def test_group_chat_updates_dropped_even_from_allowed_user() -> None:
    guard = SingleUserAuthGuard(allowed_user_id=999999)
    tg = AsyncMock()
    deps = BotDeps(
        settings=Settings(allowed_telegram_user_id=999999),
        repo=MagicMock(),
        http_client=AsyncMock(),
        tg=tg,
        gemini=None,
        auth=guard,
    )

    group_msg = {
        "update_id": 104,
        "message": {
            "message_id": 3,
            "chat": {"id": -100123456, "type": "group"},
            "from": {"id": 999999, "is_bot": False, "first_name": "Owner"},
            "text": "/stats",
        },
    }
    group_cb = {
        "update_id": 105,
        "callback_query": {
            "id": "cb-group",
            "from": {"id": 999999, "is_bot": False, "first_name": "Owner"},
            "message": {"message_id": 4, "chat": {"id": -100123456, "type": "supergroup"}},
            "data": "open:" + ("a" * 32) + ":1",
        },
    }
    assert await handle_update(group_msg, deps) is False
    assert await handle_update(group_cb, deps) is False
    tg.send_message.assert_not_awaited()
    tg.answer_callback_query.assert_not_awaited()
