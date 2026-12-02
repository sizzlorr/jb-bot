"""Tier-2 Gemini application drafter with SSRF-safe streaming live URL fallback."""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import socket
from pathlib import Path
from urllib.parse import urljoin, urlparse

import httpx

from job_blow_bot.config import ProfileConfig
from job_blow_bot.llm.gemini import GeminiClient
from job_blow_bot.llm.prompts import build_draft_prompt
from job_blow_bot.pipeline.prefilter import clean_html

logger = logging.getLogger(__name__)

_MAX_FETCH_BYTES = 512 * 1024
_MAX_REDIRECT_HOPS = 3


def validate_public_http_url(url: str) -> bool:
    """Validate URL is public http/https and reject loopback/private/link-local targets (SSRF defense)."""
    try:
        parsed = urlparse(url.strip())
    except Exception:
        return False

    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        return False

    host = parsed.hostname.lower()
    if host in ("localhost", "localhost.localdomain") or host.endswith(".local"):
        return False

    def _is_disallowed_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
        return (
            ip_obj.is_private
            or ip_obj.is_loopback
            or ip_obj.is_link_local
            or ip_obj.is_multicast
            or ip_obj.is_reserved
            or ip_obj.is_unspecified
        )

    try:
        ip_literal = ipaddress.ip_address(host)
        return not _is_disallowed_ip(ip_literal)
    except ValueError:
        pass

    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
        for info in infos:
            addr_str = info[4][0]
            ip_obj = ipaddress.ip_address(addr_str)
            if _is_disallowed_ip(ip_obj):
                return False
    except OSError:
        # DNS lookup may fail offline; treat unresolvable hosts as invalid for live fetch
        return False

    return True


async def fetch_live_job_text(
    client: httpx.AsyncClient, url: str, max_chars: int = 5000
) -> str | None:
    """Fetch and clean job description text with per-hop SSRF validation and bounded streaming."""
    current_url = (url or "").strip()
    try:
        for _ in range(_MAX_REDIRECT_HOPS + 1):
            if not await asyncio.to_thread(validate_public_http_url, current_url):
                logger.warning("Blocked unsafe or non-public URL during draft fetch.")
                return None

            async with client.stream(
                "GET", current_url, timeout=10.0, follow_redirects=False
            ) as resp:
                if resp.is_redirect:
                    location = resp.headers.get("location")
                    if not location:
                        return None
                    current_url = urljoin(current_url, location)
                    continue

                resp.raise_for_status()
                buf = bytearray()
                async for chunk in resp.aiter_bytes():
                    remaining = _MAX_FETCH_BYTES - len(buf)
                    if remaining <= 0:
                        break
                    buf.extend(chunk[:remaining])
                raw = bytes(buf).decode("utf-8", errors="replace")
                cleaned = clean_html(raw, max_chars=max_chars)
                return cleaned or None

        logger.warning("Too many redirects during live JD fetch.")
        return None
    except Exception as exc:
        logger.info("Live JD fetch fallback failed (%s); using stored summary.", type(exc).__name__)
        return None


def load_resume(resume_path: Path) -> str:
    """Load candidate resume text, falling back to docs/resume.example.md."""
    if resume_path.exists():
        return resume_path.read_text(encoding="utf-8")[:12000]
    fallback = Path("docs/resume.example.md")
    if fallback.exists():
        return fallback.read_text(encoding="utf-8")[:12000]
    return "Senior Software & AI Engineer based in Ukraine (EET), B2B contractor."


async def draft_application(
    gemini: GeminiClient,
    model: str,
    http_client: httpx.AsyncClient,
    title: str,
    company: str,
    apply_url: str,
    fallback_summary: str,
    resume_path: Path,
    profile: ProfileConfig,
) -> str:
    """Generate a tailored cover letter & screening answers via Tier-2 Gemini."""
    live_text = await fetch_live_job_text(http_client, apply_url)
    job_text = live_text or fallback_summary or f"{title} at {company}"
    resume_text = load_resume(resume_path)
    system, user = build_draft_prompt(
        title=title,
        company=company,
        apply_url=apply_url,
        job_text=job_text,
        resume_text=resume_text,
        profile=profile,
    )
    return await gemini.generate(
        model=model,
        system_instruction=system,
        user_content=user,
        temperature=0.4,
    )
