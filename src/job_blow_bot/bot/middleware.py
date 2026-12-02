"""Strict single-user private-chat authorization guard for Telegram updates."""

from __future__ import annotations

from typing import Any


def extract_update_user_id(update: dict[str, Any]) -> int | None:
    """Resolve originating Telegram user ID from any update payload."""
    for key in (
        "message",
        "edited_message",
        "callback_query",
        "inline_query",
        "my_chat_member",
    ):
        inner = update.get(key)
        if isinstance(inner, dict):
            sender = inner.get("from")
            if isinstance(sender, dict) and sender.get("id") is not None:
                return int(sender["id"])
    return None


def extract_update_chat(update: dict[str, Any]) -> dict[str, Any] | None:
    """Resolve target chat dict from message/callback updates if present."""
    for key in ("message", "edited_message", "my_chat_member"):
        inner = update.get(key)
        if isinstance(inner, dict) and isinstance(inner.get("chat"), dict):
            return inner["chat"]
    cb = update.get("callback_query")
    if isinstance(cb, dict):
        msg = cb.get("message")
        if isinstance(msg, dict) and isinstance(msg.get("chat"), dict):
            return msg["chat"]
    return None


class SingleUserAuthGuard:
    """Silently reject all Telegram updates not sent by ALLOWED_TELEGRAM_USER_ID in private chat."""

    def __init__(self, allowed_user_id: int) -> None:
        self._allowed_user_id = allowed_user_id

    def check(self, update: dict[str, Any]) -> bool:
        """Return True only if update originates from the authorized user in their private chat."""
        uid = extract_update_user_id(update)
        if uid is None or uid != self._allowed_user_id:
            return False
        chat = extract_update_chat(update)
        if chat is not None:
            chat_id = chat.get("id")
            if chat_id is None or int(chat_id) != self._allowed_user_id:
                return False
            chat_type = chat.get("type")
            if chat_type is not None and chat_type != "private":
                return False
        return True
