"""1-hour Telegram digest formatter and direct Bot API delivery."""

from __future__ import annotations

import asyncio
import html
import logging
from typing import Any
from uuid import UUID

import httpx

from job_blow_bot.models import NotifiedJob

logger = logging.getLogger(__name__)

_MAX_DIGEST_CHARS = 3850


def _esc(text: str) -> str:
    return html.escape(text or "", quote=True)


def _safe_href(url: str) -> str:
    cleaned = (url or "").strip()
    if cleaned.lower().startswith(("http://", "https://")):
        return html.escape(cleaned, quote=True)
    return "https://example.com"


def format_job_entry(index: int, job: NotifiedJob) -> str:
    """Format a single job entry inside an hourly Telegram digest."""
    title = _esc(job.title)
    company = _esc(job.company)
    href = _safe_href(job.apply_url)
    geo = _esc(job.geo_note or "Remote")
    comp = _esc(job.compensation or "Not listed")
    stack = ", ".join(_esc(s) for s in job.tech_stack[:6]) if job.tech_stack else "—"
    summary = _esc(job.summary)

    lines = [
        f"<b>#{index}</b> ⭐ <b>{job.fit_score}/10</b> — <a href=\"{href}\">{title} @ {company}</a>",
        f"🌍 <i>{geo}</i> · 💰 {comp}",
        f"🛠 {stack}",
    ]
    if summary:
        lines.append(f"📝 {summary}")
    if job.red_flags:
        flags = "; ".join(_esc(f) for f in job.red_flags[:3])
        lines.append(f"⚠️ <i>{flags}</i>")
    return "\n".join(lines)


def format_job_card(job: NotifiedJob) -> str:
    """Format an expanded single-job card for interactive actions."""
    status_badge = {
        "queued": "🆕 New",
        "notified": "📬 Notified",
        "applied": "✅ Applied",
        "ignored": "🚫 Ignored",
    }.get(job.status, job.status)

    title = _esc(job.title)
    company = _esc(job.company)
    href = _safe_href(job.apply_url)
    geo = _esc(job.geo_note or "Remote")
    comp = _esc(job.compensation or "Not listed")
    stack = ", ".join(_esc(s) for s in job.tech_stack[:8]) if job.tech_stack else "—"
    summary = _esc(job.summary or "No summary.")

    lines = [
        f"<b>{title}</b> @ <b>{company}</b>",
        f"Status: <b>{status_badge}</b> · Score: ⭐ <b>{job.fit_score}/10</b>",
        f"🌍 {geo}",
        f"💰 {comp}",
        f"🛠 {stack}",
        "",
        summary,
    ]
    if job.red_flags:
        flags = "; ".join(_esc(f) for f in job.red_flags)
        lines.append(f"\n⚠️ Red flags: <i>{flags}</i>")
    lines.append(f"\n🔗 <a href=\"{href}\">Direct Apply Link</a>")
    return "\n".join(lines)


def format_digest_chunks(
    jobs: list[NotifiedJob], window_label: str = "1h"
) -> list[tuple[str, list[tuple[int, NotifiedJob]]]]:
    """Split digest entries into Telegram-safe HTML messages (<= 3850 chars)."""
    if not jobs:
        return []

    header = f"🎯 <b>Remote Engineering Digest ({_esc(window_label)} window · {len(jobs)} fit)</b>\n"
    chunks: list[tuple[str, list[tuple[int, NotifiedJob]]]] = []
    current_lines: list[str] = [header]
    current_items: list[tuple[int, NotifiedJob]] = []
    current_len = len(header)

    for idx, job in enumerate(jobs, start=1):
        entry = format_job_entry(idx, job)
        sep = "\n\n"
        addition_len = len(sep) + len(entry)
        if current_items and (current_len + addition_len > _MAX_DIGEST_CHARS):
            chunks.append(("\n".join(current_lines), current_items))
            cont_header = f"🎯 <b>Digest continued ({_esc(window_label)})</b>\n"
            current_lines = [cont_header, entry]
            current_items = [(idx, job)]
            current_len = len(cont_header) + len(entry)
        else:
            if current_items:
                current_lines.append("")
            current_lines.append(entry)
            current_items.append((idx, job))
            current_len += addition_len

    if current_items:
        chunks.append(("\n".join(current_lines), current_items))
    return chunks


def _build_digest_reply_markup(indexed_jobs: list[tuple[int, NotifiedJob]]) -> dict[str, Any]:
    """Build inline keyboard JSON for Telegram Bot API sendMessage."""
    if len(indexed_jobs) == 1:
        idx, job = indexed_jobs[0]
        jhex = job.id.hex
        return {
            "inline_keyboard": [
                [
                    {"text": "📝 Draft Application", "callback_data": f"draft:{jhex}:{idx}"},
                    {"text": "🔗 Apply", "url": job.apply_url},
                ],
                [
                    {"text": "✅ Applied", "callback_data": f"apply:{jhex}"},
                    {"text": "🚫 Ignore", "callback_data": f"ignore:{jhex}"},
                ],
            ]
        }

    rows: list[list[dict[str, str]]] = []
    row: list[dict[str, str]] = []
    for idx, job in indexed_jobs:
        short_co = job.company[:14]
        row.append(
            {
                "text": f"#{idx} {short_co} · {job.fit_score}/10",
                "callback_data": f"open:{job.id.hex}:{idx}",
            }
        )
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    return {"inline_keyboard": rows}


async def _post_telegram_message(
    client: httpx.AsyncClient, bot_token: str, payload: dict[str, Any]
) -> int:
    """Send a single Telegram sendMessage payload with transient network retries."""
    api_url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    data: dict[str, Any] | None = None
    for attempt, delay in enumerate((0.0, 1.5, 3.0), start=1):
        if delay > 0:
            await asyncio.sleep(delay)
        try:
            resp = await client.post(api_url, json=payload, timeout=20.0)
            resp.raise_for_status()
            data = resp.json()
            break
        except (httpx.ConnectError, httpx.TimeoutException, httpx.RemoteProtocolError) as exc:
            if attempt == 3:
                raise
            logger.warning(
                "Telegram sendMessage transient error (%s), retry %d/3",
                type(exc).__name__,
                attempt,
            )

    if not data or not data.get("ok"):
        raise RuntimeError(f"Telegram sendMessage error: {(data or {}).get('description', 'unknown')}")
    return int(data["result"]["message_id"])


async def send_text_to_telegram(
    client: httpx.AsyncClient,
    bot_token: str,
    chat_id: int,
    text: str,
) -> int:
    """Send a concise HTML status message to Telegram."""
    return await _post_telegram_message(
        client,
        bot_token,
        {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        },
    )


async def send_digest_to_telegram(
    client: httpx.AsyncClient,
    bot_token: str,
    chat_id: int,
    jobs: list[NotifiedJob],
    window_label: str = "1h",
) -> list[tuple[list[UUID], int]]:
    """Send 1h job digest chunks via Telegram Bot API; return [(job_ids, message_id), ...]."""
    chunks = format_digest_chunks(jobs, window_label=window_label)
    delivered: list[tuple[list[UUID], int]] = []

    for text, indexed_jobs in chunks:
        payload = {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
            "reply_markup": _build_digest_reply_markup(indexed_jobs),
        }
        msg_id = await _post_telegram_message(client, bot_token, payload)
        delivered.append(([j.id for _, j in indexed_jobs], msg_id))

    return delivered
