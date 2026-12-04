"""Telegram bot command and inline callback handlers (pure async httpx)."""

from __future__ import annotations

import asyncio
import html
import logging
import re
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import httpx

from job_blow_bot.bot.keyboards import expired_card_keyboard, job_card_keyboard
from job_blow_bot.bot.middleware import SingleUserAuthGuard
from job_blow_bot.bot.telegram_api import TelegramClient
from job_blow_bot.config import Settings, load_profile_config
from job_blow_bot.db.repository import JobRepository
from job_blow_bot.llm.drafter import draft_application, validate_public_http_url
from job_blow_bot.llm.gemini import DailyQuotaExhaustedError, GeminiClient, GeminiError
from job_blow_bot.models import FunnelDelta, ScrapeAuditEntry
from job_blow_bot.pipeline.digest import format_job_card
from job_blow_bot.pipeline.prefilter import compact_company_key, normalize_mute_pattern
from job_blow_bot.sources.ats import verify_ats_board

logger = logging.getLogger(__name__)

CALLBACK_PATTERN = re.compile(r"^(open|draft|apply|ignore):([0-9a-f]{32})(?::(\d{1,2}))?$")
SLUG_PATTERN = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")
VALID_PROVIDERS = frozenset({"greenhouse", "lever", "ashby", "workable"})

_RECENT_FILTER_ALIASES = {
    "all": "all",
    "triaged": "triaged",
    "llm": "triaged",
    "gemini": "triaged",
    "geo": "geo_rejected",
    "geo_rejected": "geo_rejected",
    "low": "low_score",
    "low_score": "low_score",
    "pre": "pre_filtered",
    "prefilter": "pre_filtered",
    "pre_filtered": "pre_filtered",
    "ok": "qualified",
    "qualified": "qualified",
    "match": "qualified",
    "matches": "qualified",
}
_OUTCOME_EMOJI = {
    "qualified": "✅",
    "geo_rejected": "🌍",
    "low_score": "📉",
    "pre_filtered": "🧹",
}


def parse_recent_args(parts: list[str]) -> tuple[str, int] | None:
    """Parse /recent [filter] [limit] arguments into (outcome_filter, clamped_limit)."""
    if len(parts) == 1:
        return "all", 15
    if len(parts) == 2:
        arg = parts[1].strip().lower()
        if arg.isdigit():
            return "all", max(1, min(30, int(arg)))
        if arg in _RECENT_FILTER_ALIASES:
            return _RECENT_FILTER_ALIASES[arg], 15
        return None
    if len(parts) == 3:
        flt = parts[1].strip().lower()
        lim = parts[2].strip()
        if flt in _RECENT_FILTER_ALIASES and lim.isdigit():
            return _RECENT_FILTER_ALIASES[flt], max(1, min(30, int(lim)))
        return None
    return None


def _format_recent_scrapes(
    entries: list[ScrapeAuditEntry],
    summary_24h: dict[str, int],
    outcome_filter: str,
) -> str:
    header = (
        f"🔍 <b>Recent Scraped Positions</b> (filter: <code>{html.escape(outcome_filter)}</code>)\n"
        f"<i>Last 24h: ✅ {summary_24h.get('qualified', 0)} qualified | "
        f"🌍 {summary_24h.get('geo_rejected', 0)} geo_rej | "
        f"📉 {summary_24h.get('low_score', 0)} low | "
        f"🧹 {summary_24h.get('pre_filtered', 0)} pre_filt</i>"
    )
    if not entries:
        return (
            f"{header}\n\n"
            "No scraped positions recorded for this filter yet. Trigger /scan to populate."
        )

    blocks = [header]
    for e in entries:
        emoji = _OUTCOME_EMOJI.get(e.outcome, "•")
        title_esc = html.escape(e.title)
        url = (e.apply_url or "").strip()
        if url.lower().startswith(("http://", "https://")):
            title_part = f"<a href=\"{html.escape(url, quote=True)}\"><b>{title_esc}</b></a>"
        else:
            title_part = f"<b>{title_esc}</b>"
        line1 = (
            f"{emoji} {title_part} @ <b>{html.escape(e.company)}</b> "
            f"[<code>{html.escape(e.source)}</code>]"
        )

        meta: list[str] = []
        if e.scraped_at is not None:
            meta.append(e.scraped_at.strftime("%H:%M UTC"))
        meta.append(html.escape(e.location or "Unspecified"))
        if e.fit_score is not None:
            meta.append(f"{e.fit_score}/10")
        meta.append(html.escape(e.outcome))
        reason = (e.reason or "").strip()
        if len(reason) > 160:
            reason = reason[:157].rstrip() + "..."
        line2 = f"   {' · '.join(meta)}"
        if reason:
            line2 += f" — <i>{html.escape(reason)}</i>"
        blocks.append(f"{line1}\n{line2}")
    return "\n\n".join(blocks)


@dataclass(slots=True)
class BotDeps:
    """Dependencies injected into Telegram update handlers."""

    settings: Settings
    repo: JobRepository
    http_client: httpx.AsyncClient
    tg: TelegramClient
    gemini: GeminiClient | None
    auth: SingleUserAuthGuard


def parse_callback_payload(data: str | None) -> tuple[str, UUID, int] | None:
    """Strictly validate and parse inline button callback payloads."""
    if not data:
        return None
    match = CALLBACK_PATTERN.fullmatch(data.strip())
    if not match:
        return None
    action = match.group(1)
    job_uuid = UUID(hex=match.group(2))
    idx = int(match.group(3) or 0)
    return action, job_uuid, idx


def recover_job_from_message(message: dict[str, Any] | None, idx: int) -> tuple[str, str, str] | None:
    """Recover (title, company, apply_url) from Telegram message text_link entities after 8h DB TTL."""
    if not isinstance(message, dict):
        return None
    entities = message.get("entities") or []
    text = str(message.get("text") or "")
    links = [
        ent
        for ent in entities
        if isinstance(ent, dict) and ent.get("type") == "text_link" and ent.get("url")
    ]
    if not links:
        return None

    chosen = links[idx - 1] if (1 <= idx <= len(links)) else links[0]
    url = str(chosen.get("url") or "").strip()
    if not validate_public_http_url(url):
        return None

    offset = int(chosen.get("offset", 0))
    length = int(chosen.get("length", 0))
    span = text[offset : offset + length].strip()
    if " @ " in span:
        title, company = span.rsplit(" @ ", 1)
    else:
        title, company = span or "Remote Role", "Company"
    return title.strip(), company.strip(), url


def _chunk_text(text: str, limit: int = 3900) -> list[str]:
    if len(text) <= limit:
        return [text]
    chunks: list[str] = []
    remaining = text
    while len(remaining) > limit:
        split_at = remaining.rfind("\n\n", 0, limit)
        if split_at <= 0:
            split_at = remaining.rfind("\n", 0, limit)
        if split_at <= 0:
            split_at = limit
        chunks.append(remaining[:split_at].strip())
        remaining = remaining[split_at:].strip()
    if remaining:
        chunks.append(remaining)
    return chunks


def _format_stats_message(stats: dict[str, dict[str, int]]) -> str:
    def _block(label: str, d: dict[str, int]) -> str:
        return (
            f"<b>{label}</b>\n"
            f"• Scraped (new): <b>{d['scraped']}</b>\n"
            f"• Pre-filtered: {d['pre_filtered']} | Geo-rejected: {d['geo_rejected']} | Low score: {d['low_score']}\n"
            f"• Notified: <b>{d['notified']}</b> | Drafted: {d['drafted']} | Applied: <b>{d['applied']}</b> | Ignored: {d['ignored']}"
        )

    return "\n\n".join(
        [
            "📊 <b>Job Funnel Stats (UTC)</b>",
            _block("Today", stats["today"]),
            _block("Last 7 Days", stats["last_7_days"]),
            _block("All Time", stats["all_time"]),
        ]
    )


async def _handle_message(message: dict[str, Any], deps: BotDeps) -> None:
    text = str(message.get("text") or "").strip()
    chat = message.get("chat") or {}
    chat_id = int(chat.get("id", deps.settings.allowed_telegram_user_id))
    if not text.startswith("/"):
        return

    parts = text.split()
    cmd = parts[0].split("@")[0].lower()

    if cmd in ("/start", "/help"):
        await deps.tg.send_message(
            chat_id,
            "🤖 <b>Job Blow Bot — Remote Co-Pilot</b>\n\n"
            "• /scan — Trigger an immediate worldwide scan\n"
            "• /recent [all|triaged|geo|low|prefilter|qualified] [N] — Inspect recently scraped positions &amp; filter reasons\n"
            "• /stats — View scraping &amp; application funnel stats\n"
            "• /companies — List tracked ATS company boards\n"
            "• /add_company &lt;provider&gt; &lt;slug&gt; — Add Greenhouse/Lever/Ashby/Workable board\n"
            "• /remove_company &lt;provider&gt; &lt;slug&gt; — Disable an ATS board\n"
            "• /mute &lt;company|domain&gt; [days|forever] — Pause search for a company/domain (default 90d)\n"
            "• /unmute &lt;company|domain&gt; — Resume search for a muted company/domain\n"
            "• /muted — List active company/domain mutes\n\n"
            "Hourly digests auto-prune un-applied jobs from Neon after "
            f"{deps.settings.notified_retention_hours}h; you can still Draft or Apply via the Telegram links anytime.",
        )
        return

    if cmd == "/scan":
        url = (
            f"http://{deps.settings.worker_trigger_host}:"
            f"{deps.settings.worker_trigger_port}/trigger"
        )
        headers = {"X-Trigger-Secret": deps.settings.worker_trigger_secret}
        try:
            resp = await deps.http_client.post(url, headers=headers, timeout=5.0)
            if resp.status_code == 202:
                await deps.tg.send_message(chat_id, "🚀 On-demand scan triggered. Digest will arrive when ready.", parse_mode=None)
            elif resp.status_code == 403:
                await deps.tg.send_message(chat_id, "❌ Trigger rejected: check WORKER_TRIGGER_SECRET.", parse_mode=None)
            else:
                await deps.tg.send_message(chat_id, f"⚠️ Worker trigger returned HTTP {resp.status_code}.", parse_mode=None)
        except Exception as exc:
            logger.warning("Failed to trigger worker scan: %s", type(exc).__name__)
            await deps.tg.send_message(chat_id, "⚠️ Could not reach job-worker trigger endpoint. Is job-worker running?", parse_mode=None)
        return

    if cmd == "/stats":
        stats = await deps.repo.get_funnel_stats()
        await deps.tg.send_message(chat_id, _format_stats_message(stats))
        return

    if cmd == "/recent":
        parsed_recent = parse_recent_args(parts)
        if parsed_recent is None:
            await deps.tg.send_message(
                chat_id,
                "Usage: <code>/recent [all|triaged|geo|low|prefilter|qualified] [1-30]</code>\n"
                "Examples: <code>/recent</code>, <code>/recent triaged 20</code>, <code>/recent geo</code>",
            )
            return
        outcome_filter, limit = parsed_recent
        entries = await deps.repo.list_recent_scrapes(
            outcome_filter=outcome_filter, limit=limit
        )
        summary_24h = await deps.repo.get_recent_scrape_summary(hours=24)
        text_msg = _format_recent_scrapes(entries, summary_24h, outcome_filter)
        for chunk in _chunk_text(text_msg):
            await deps.tg.send_message(chat_id, chunk)
        return

    if cmd == "/companies":
        companies = await deps.repo.list_companies(enabled_only=True)
        if not companies:
            await deps.tg.send_message(chat_id, "No active ATS companies configured.", parse_mode=None)
            return
        grouped: dict[str, list[str]] = {}
        for c in companies:
            grouped.setdefault(c.provider, []).append(c.slug)
        lines = ["🏢 <b>Active ATS Company Boards</b>"]
        for provider, slugs in sorted(grouped.items()):
            lines.append(f"• <b>{html.escape(provider)}</b>: {', '.join(html.escape(s) for s in slugs)}")
        await deps.tg.send_message(chat_id, "\n".join(lines))
        return

    if cmd == "/add_company":
        if len(parts) != 3:
            await deps.tg.send_message(
                chat_id,
                "Usage: <code>/add_company &lt;greenhouse|lever|ashby|workable&gt; &lt;slug&gt;</code>",
            )
            return
        provider = parts[1].lower().strip()
        slug = parts[2].strip()
        if provider not in VALID_PROVIDERS or not SLUG_PATTERN.fullmatch(slug):
            await deps.tg.send_message(
                chat_id,
                "❌ Invalid provider or slug. Provider must be greenhouse/lever/ashby/workable; "
                "slug may contain only letters, digits, '-' or '_'.",
                parse_mode=None,
            )
            return

        ok, msg = await verify_ats_board(deps.http_client, provider, slug)
        if not ok:
            await deps.tg.send_message(
                chat_id,
                f"❌ Could not verify <code>{html.escape(provider)}:{html.escape(slug)}</code> — {html.escape(msg)}",
            )
            return

        inserted = await deps.repo.add_company(provider, slug, added_via="telegram")
        verb = "Added" if inserted else "Re-enabled"
        await deps.tg.send_message(
            chat_id,
            f"✅ {verb} <b>{html.escape(provider)}:{html.escape(slug)}</b>. {html.escape(msg)}",
        )
        return

    if cmd == "/remove_company":
        if len(parts) != 3:
            await deps.tg.send_message(
                chat_id,
                "Usage: <code>/remove_company &lt;provider&gt; &lt;slug&gt;</code>",
            )
            return
        provider = parts[1].lower().strip()
        slug = parts[2].strip()
        if provider not in VALID_PROVIDERS or not SLUG_PATTERN.fullmatch(slug):
            await deps.tg.send_message(chat_id, "❌ Invalid provider or slug.", parse_mode=None)
            return
        disabled = await deps.repo.disable_company(provider, slug)
        if disabled:
            await deps.tg.send_message(
                chat_id,
                f"🗑 Disabled <b>{html.escape(provider)}:{html.escape(slug)}</b>.",
            )
        else:
            await deps.tg.send_message(chat_id, "ℹ️ Company board was not active.", parse_mode=None)
        return

    if cmd == "/mute":
        if len(parts) not in (2, 3):
            await deps.tg.send_message(
                chat_id,
                "Usage: <code>/mute &lt;company_or_domain&gt; [days|forever]</code>\n"
                "Example: <code>/mute elevenlabs 90</code>",
            )
            return
        pattern = normalize_mute_pattern(parts[1])
        if pattern is None:
            await deps.tg.send_message(
                chat_id,
                "❌ Invalid company or domain pattern. Use letters, digits, '.', '-', or '_'.",
                parse_mode=None,
            )
            return

        profile = load_profile_config(deps.settings.profile_config_path)
        days: int | None = profile.filters.application_cooldown_days
        if len(parts) == 3:
            arg = parts[2].strip().lower()
            if arg in ("forever", "permanent", "0"):
                days = None
            else:
                try:
                    parsed_days = int(arg)
                    if not (1 <= parsed_days <= 3650):
                        raise ValueError
                    days = parsed_days
                except ValueError:
                    await deps.tg.send_message(
                        chat_id,
                        "❌ Duration must be 1–3650 days or 'forever'.",
                        parse_mode=None,
                    )
                    return

        until = await deps.repo.mute_company(pattern, days=days, reason="manual")
        until_str = (
            f"until <b>{until.strftime('%Y-%m-%d')} UTC</b> ({days}d)"
            if until is not None
            else "<b>permanently</b>"
        )
        await deps.tg.send_message(
            chat_id,
            f"⏸ Muted <code>{html.escape(pattern)}</code> {until_str}.",
        )
        return

    if cmd == "/unmute":
        if len(parts) != 2:
            await deps.tg.send_message(
                chat_id,
                "Usage: <code>/unmute &lt;company_or_domain&gt;</code>",
            )
            return
        pattern = normalize_mute_pattern(parts[1])
        if pattern is None:
            await deps.tg.send_message(chat_id, "❌ Invalid company or domain pattern.", parse_mode=None)
            return
        removed = await deps.repo.unmute_company(pattern)
        profile = load_profile_config(deps.settings.profile_config_path)
        in_yaml = any(
            normalize_mute_pattern(raw) == pattern
            for raw in profile.filters.muted_companies
        )
        if removed:
            note = " (Note: still listed in config/profile.yaml.)" if in_yaml else ""
            await deps.tg.send_message(
                chat_id,
                f"▶️ Unmuted <code>{html.escape(pattern)}</code>.{html.escape(note)}",
            )
        else:
            await deps.tg.send_message(
                chat_id,
                f"ℹ️ <code>{html.escape(pattern)}</code> was not muted in DB."
                + (" (Still listed in config/profile.yaml.)" if in_yaml else ""),
            )
        return

    if cmd == "/muted":
        db_mutes = await deps.repo.list_active_mutes()
        profile = load_profile_config(deps.settings.profile_config_path)
        static_mutes = [
            m for raw in profile.filters.muted_companies if (m := normalize_mute_pattern(raw))
        ]
        if not db_mutes and not static_mutes:
            await deps.tg.send_message(chat_id, "No active company or domain mutes.", parse_mode=None)
            return
        lines = ["⏸ <b>Muted Companies &amp; Domains</b>"]
        for row in db_mutes:
            until = row["muted_until"]
            until_txt = until.strftime("%Y-%m-%d UTC") if until is not None else "permanent"
            reason = str(row["reason"] or "manual")
            lines.append(
                f"• <code>{html.escape(str(row['pattern']))}</code> — {html.escape(until_txt)} ({html.escape(reason)})"
            )
        for pat in static_mutes:
            lines.append(f"• <code>{html.escape(pat)}</code> — config/profile.yaml")
        await deps.tg.send_message(chat_id, "\n".join(lines))


async def _handle_callback(callback: dict[str, Any], deps: BotDeps) -> None:
    cb_id = str(callback.get("id") or "")
    parsed = parse_callback_payload(callback.get("data"))
    if parsed is None:
        await deps.tg.answer_callback_query(cb_id, text="Invalid action payload.")
        return

    action, job_id, idx = parsed
    msg = callback.get("message") if isinstance(callback.get("message"), dict) else None
    chat_id = int(((msg or {}).get("chat") or {}).get("id", deps.settings.allowed_telegram_user_id))
    message_id = int((msg or {}).get("message_id", 0))

    if action == "open":
        job = await deps.repo.get_job(job_id)
        if job is not None:
            await deps.tg.send_message(
                chat_id,
                format_job_card(job),
                reply_markup=job_card_keyboard(job.id.hex, job.apply_url, job.status, idx=idx),
            )
            await deps.tg.answer_callback_query(cb_id)
            return

        recovered = recover_job_from_message(msg, idx)
        if recovered is not None:
            title, company, apply_url = recovered
            await deps.tg.send_message(
                chat_id,
                f"<b>{html.escape(title)}</b> @ <b>{html.escape(company)}</b>\n"
                f"<i>Archived from DB after {deps.settings.notified_retention_hours}h TTL — "
                f"link &amp; live drafting still work!</i>\n\n"
                f"🔗 <a href=\"{html.escape(apply_url, quote=True)}\">Direct Apply Link</a>",
                reply_markup=expired_card_keyboard(job_id.hex, apply_url, idx),
            )
            await deps.tg.answer_callback_query(cb_id)
            return

        await deps.tg.answer_callback_query(cb_id, text="Job expired from DB and link not found.", show_alert=True)
        return

    if action in ("apply", "ignore"):
        new_status = "applied" if action == "apply" else "ignored"
        job, changed = await deps.repo.transition_job_status(job_id, new_status)
        if job is not None:
            if message_id:
                await deps.tg.edit_reply_markup(
                    chat_id,
                    message_id,
                    reply_markup=job_card_keyboard(job.id.hex, job.apply_url, job.status, idx=idx),
                )
            label = "Marked Applied ✅" if new_status == "applied" else "Ignored 🚫"
            await deps.tg.answer_callback_query(cb_id, text=label if changed else f"Already {new_status}.")

            if changed and new_status == "applied":
                profile = load_profile_config(deps.settings.profile_config_path)
                limit = profile.filters.max_applications_per_company
                days = profile.filters.application_cooldown_days
                key = compact_company_key(job.company)
                if limit > 0 and key:
                    recent = await deps.repo.count_recent_applications(key, days)
                    if recent >= limit:
                        await deps.repo.mute_company(
                            key,
                            days=days,
                            reason=f"auto: {recent} apps in {days}d",
                        )
                        await deps.tg.send_message(
                            chat_id,
                            f"⏸ Auto-muted <b>{html.escape(job.company)}</b> for {days} days "
                            f"(reached {recent} applications in {days}d). "
                            f"Use <code>/unmute {html.escape(key)}</code> to override.",
                        )
            return

        await deps.repo.increment_funnel_stats(
            FunnelDelta(
                applied=1 if new_status == "applied" else 0,
                ignored=1 if new_status == "ignored" else 0,
            )
        )
        await deps.tg.answer_callback_query(cb_id, text=f"Recorded {new_status} (post-TTL).")
        return

    if action == "draft":
        if deps.gemini is None:
            await deps.tg.answer_callback_query(cb_id, text="GEMINI_API_KEY is not configured.", show_alert=True)
            return

        job = await deps.repo.get_job(job_id)
        if job is not None:
            title, company, apply_url, fallback_summary = (
                job.title,
                job.company,
                job.apply_url,
                job.summary,
            )
        else:
            recovered = recover_job_from_message(msg, idx)
            if recovered is None:
                await deps.tg.answer_callback_query(cb_id, text="Job expired and apply link not found.", show_alert=True)
                return
            title, company, apply_url = recovered
            fallback_summary = ""

        await deps.tg.answer_callback_query(cb_id, text="✍️ Drafting application with Gemini...")
        profile = load_profile_config(deps.settings.profile_config_path)
        try:
            draft_text = await draft_application(
                gemini=deps.gemini,
                model=deps.settings.llm_draft_model,
                http_client=deps.http_client,
                title=title,
                company=company,
                apply_url=apply_url,
                fallback_summary=fallback_summary,
                resume_path=deps.settings.resume_path,
                profile=profile,
            )
        except DailyQuotaExhaustedError:
            await deps.tg.send_message(
                chat_id,
                "⚠️ Gemini daily free-tier quota is exhausted for today. Please try again tomorrow.",
                parse_mode=None,
            )
            return
        except GeminiError as exc:
            logger.warning("Gemini draft error: %s", exc)
            await deps.tg.send_message(
                chat_id,
                "⚠️ Gemini failed to generate draft. Please try again shortly.",
                parse_mode=None,
            )
            return

        await deps.repo.increment_funnel_stats(FunnelDelta(drafted=1))
        using_template = not deps.settings.resume_path.exists()
        prefix = f"📝 <b>Application Draft — {html.escape(title)} @ {html.escape(company)}</b>"
        if using_template:
            prefix += "\n<i>(Using docs/resume.example.md — add your resume to docs/resume.md to personalize.)</i>"
        full_msg = f"{prefix}\n\n{html.escape(draft_text)}"
        for chunk in _chunk_text(full_msg):
            await deps.tg.send_message(chat_id, chunk)


async def handle_update(update: dict[str, Any], deps: BotDeps) -> bool:
    """Enforce single-user auth and dispatch a Telegram update. Returns False if dropped."""
    if not deps.auth.check(update):
        return False

    try:
        if isinstance(update.get("message"), dict):
            await _handle_message(update["message"], deps)
        elif isinstance(update.get("callback_query"), dict):
            await _handle_callback(update["callback_query"], deps)
    except Exception as exc:
        logger.exception("Error handling Telegram update: %s", exc)
    return True


def spawn_update_task(
    update: dict[str, Any], deps: BotDeps, active_tasks: set[asyncio.Task[bool]]
) -> None:
    """Dispatch authorized updates concurrently without blocking polling."""
    if not deps.auth.check(update):
        return
    task = asyncio.create_task(handle_update(update, deps))
    active_tasks.add(task)
    task.add_done_callback(active_tasks.discard)
