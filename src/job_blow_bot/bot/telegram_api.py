"""Lightweight async httpx client for the Telegram Bot API."""

from __future__ import annotations

from typing import Any

import httpx


class TelegramAPIError(RuntimeError):
    """Raised when the Telegram Bot API returns ok=false."""


class TelegramClient:
    """Minimal async Telegram Bot API wrapper with zero heavy framework overhead."""

    def __init__(self, http_client: httpx.AsyncClient, bot_token: str) -> None:
        self._http = http_client
        self._base_url = f"https://api.telegram.org/bot{bot_token}"

    async def _call(
        self, method: str, payload: dict[str, Any], timeout: float = 20.0
    ) -> Any:
        resp = await self._http.post(
            f"{self._base_url}/{method}", json=payload, timeout=timeout
        )
        resp.raise_for_status()
        data = resp.json()
        if not data.get("ok"):
            raise TelegramAPIError(f"{method} failed: {data.get('description', 'unknown')}")
        return data.get("result")

    async def get_updates(
        self,
        offset: int | None = None,
        timeout: int = 30,
        allowed_updates: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Long-poll Telegram for incoming updates."""
        payload: dict[str, Any] = {
            "timeout": timeout,
            "allowed_updates": allowed_updates or ["message", "callback_query"],
        }
        if offset is not None:
            payload["offset"] = offset
        result = await self._call("getUpdates", payload, timeout=float(timeout + 10))
        return list(result or [])

    async def send_message(
        self,
        chat_id: int,
        text: str,
        parse_mode: str | None = "HTML",
        disable_web_page_preview: bool = True,
        reply_markup: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Send a message to a chat."""
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "text": text,
            "disable_web_page_preview": disable_web_page_preview,
        }
        if parse_mode:
            payload["parse_mode"] = parse_mode
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        return await self._call("sendMessage", payload)

    async def edit_reply_markup(
        self,
        chat_id: int,
        message_id: int,
        reply_markup: dict[str, Any] | None = None,
    ) -> None:
        """Edit inline keyboard markup on an existing message."""
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "message_id": message_id,
            "reply_markup": reply_markup or {"inline_keyboard": []},
        }
        await self._call("editMessageReplyMarkup", payload)

    async def answer_callback_query(
        self,
        callback_query_id: str,
        text: str | None = None,
        show_alert: bool = False,
    ) -> None:
        """Acknowledge an inline button tap."""
        payload: dict[str, Any] = {
            "callback_query_id": callback_query_id,
            "show_alert": show_alert,
        }
        if text:
            payload["text"] = text
        await self._call("answerCallbackQuery", payload)
