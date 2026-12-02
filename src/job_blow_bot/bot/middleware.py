"""Strict single-user authorization guard for Telegram updates."""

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


class SingleUserAuthGuard:
    """Silently reject all Telegram updates not sent by ALLOWED_TELEGRAM_USER_ID."""

    def __init__(self, allowed_user_id: int) -> None:
        self._allowed_user_id = allowed_user_id

    def check(self, update: dict[str, Any]) -> bool:
        """Return True only if update originates strictly from the authorized user."""
        uid = extract_update_user_id(update)
        return uid is not None and uid == self._allowed_user_id
