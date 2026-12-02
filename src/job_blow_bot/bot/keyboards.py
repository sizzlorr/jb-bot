"""Inline keyboard builders returning Telegram Bot API markup dicts."""

from __future__ import annotations

from typing import Any


def _safe_button_url(url: str) -> str | None:
    cleaned = (url or "").strip()
    if cleaned.lower().startswith(("http://", "https://")):
        return cleaned
    return None


def job_card_keyboard(
    job_id_hex: str,
    apply_url: str,
    status: str = "notified",
    idx: int = 0,
) -> dict[str, Any]:
    """Build inline buttons for an active job card."""
    apply_label = "✅ Applied" if status == "applied" else "Mark Applied"
    ignore_label = "🚫 Ignored" if status == "ignored" else "Ignore"
    row1: list[dict[str, str]] = [
        {"text": "📝 Draft Application", "callback_data": f"draft:{job_id_hex}:{idx}"},
    ]
    safe_url = _safe_button_url(apply_url)
    if safe_url is not None:
        row1.append({"text": "🔗 Apply", "url": safe_url})
    return {
        "inline_keyboard": [
            row1,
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
    row: list[dict[str, str]] = [
        {"text": "📝 Draft Application", "callback_data": f"draft:{job_id_hex}:{idx}"},
    ]
    safe_url = _safe_button_url(apply_url)
    if safe_url is not None:
        row.append({"text": "🔗 Apply", "url": safe_url})
    return {"inline_keyboard": [row]}
