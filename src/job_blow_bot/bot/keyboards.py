"""Inline keyboard builders returning Telegram Bot API markup dicts."""

from __future__ import annotations

from typing import Any


def job_card_keyboard(
    job_id_hex: str,
    apply_url: str,
    status: str = "notified",
    idx: int = 0,
) -> dict[str, Any]:
    """Build inline buttons for an active job card."""
    apply_label = "✅ Applied" if status == "applied" else "Mark Applied"
    ignore_label = "🚫 Ignored" if status == "ignored" else "Ignore"
    return {
        "inline_keyboard": [
            [
                {"text": "📝 Draft Application", "callback_data": f"draft:{job_id_hex}:{idx}"},
                {"text": "🔗 Apply", "url": apply_url},
            ],
            [
                {"text": apply_label, "callback_data": f"apply:{job_id_hex}"},
                {"text": ignore_label, "callback_data": f"ignore:{job_id_hex}"},
            ],
        ]
    }


def expired_card_keyboard(
    job_id_hex: str, apply_url: str, idx: int
) -> dict[str, Any]:
    """Build inline buttons when a job was pruned from Neon after the 8h TTL."""
    return {
        "inline_keyboard": [
            [
                {"text": "📝 Draft Application", "callback_data": f"draft:{job_id_hex}:{idx}"},
                {"text": "🔗 Apply", "url": apply_url},
            ]
        ]
    }
