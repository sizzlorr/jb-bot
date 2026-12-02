"""Global remote-first JSON and RSS feed adapters."""

from __future__ import annotations

import asyncio
import xml.etree.ElementTree as ET
from typing import Any

import httpx

from job_blow_bot.models import RawJob, SourceOutcome
from job_blow_bot.pipeline.prefilter import clean_html
from job_blow_bot.sources.base import run_isolated

_MAX_RSS_BYTES = 2 * 1024 * 1024


async def fetch_remoteok(client: httpx.AsyncClient, sem: asyncio.Semaphore) -> list[RawJob]:
    """Fetch remote engineering jobs from RemoteOK JSON API."""
    async with sem:
        resp = await client.get("https://remoteok.com/api")
        resp.raise_for_status()
        payload = resp.json()

    if not isinstance(payload, list):
        return []

    jobs: list[RawJob] = []
    for item in payload:
        if not isinstance(item, dict) or not item.get("position") or not item.get("url"):
            continue
        sal_min = item.get("salary_min")
        sal_max = item.get("salary_max")
        comp = f"${sal_min}-${sal_max}" if sal_min or sal_max else ""
        jobs.append(
            RawJob(
                source="remoteok",
                company=str(item.get("company") or "Unknown").strip(),
                title=str(item.get("position") or "").strip(),
                apply_url=str(item.get("apply_url") or item.get("url") or "").strip(),
                location=str(item.get("location") or "Remote").strip(),
                description=clean_html(str(item.get("description") or ""), max_chars=4000),
                compensation=comp,
                posted_at=str(item.get("date") or ""),
            )
        )
    return jobs


def _parse_wwr_title(raw_title: str) -> tuple[str, str]:
    """Split WWR RSS title format 'Company: Job Title'."""
    if ":" in raw_title:
        company, title = raw_title.split(":", 1)
        return company.strip(), title.strip()
    return "Unknown", raw_title.strip()


async def fetch_wwr(client: httpx.AsyncClient, sem: asyncio.Semaphore) -> list[RawJob]:
    """Fetch remote jobs from We Work Remotely RSS feeds."""
    feed_urls = (
        "https://weworkremotely.com/categories/remote-programming-jobs.rss",
        "https://weworkremotely.com/categories/remote-devops-sysadmin-jobs.rss",
    )
    jobs: list[RawJob] = []
    seen_links: set[str] = set()

    for feed_url in feed_urls:
        async with sem:
            resp = await client.get(feed_url)
            resp.raise_for_status()
            if len(resp.content) > _MAX_RSS_BYTES:
                raise ValueError(f"RSS feed exceeded {_MAX_RSS_BYTES} byte limit ({len(resp.content)} bytes)")
            xml_text = resp.text

        root = ET.fromstring(xml_text)
        for item in root.findall("./channel/item"):
            raw_title = (item.findtext("title") or "").strip()
            link = (item.findtext("link") or "").strip()
            if not raw_title or not link or link in seen_links:
                continue
            seen_links.add(link)
            company, title = _parse_wwr_title(raw_title)
            region = (item.findtext("region") or "Remote").strip()
            jobs.append(
                RawJob(
                    source="weworkremotely",
                    company=company,
                    title=title,
                    apply_url=link,
                    location=region,
                    description=clean_html((item.findtext("description") or "").strip(), max_chars=4000),
                    posted_at=(item.findtext("pubDate") or "").strip(),
                )
            )
    return jobs


async def fetch_remotive(client: httpx.AsyncClient, sem: asyncio.Semaphore) -> list[RawJob]:
    """Fetch software engineering jobs from Remotive public API."""
    async with sem:
        resp = await client.get("https://remotive.com/api/remote-jobs?category=software-dev")
        resp.raise_for_status()
        payload = resp.json()

    jobs: list[RawJob] = []
    for item in payload.get("jobs", []):
        title = str(item.get("title") or "").strip()
        url = str(item.get("url") or "").strip()
        if not title or not url:
            continue
        jobs.append(
            RawJob(
                source="remotive",
                company=str(item.get("company_name") or "Unknown").strip(),
                title=title,
                apply_url=url,
                location=str(item.get("candidate_required_location") or "Worldwide").strip(),
                description=clean_html(str(item.get("description") or ""), max_chars=4000),
                compensation=str(item.get("salary") or "").strip(),
                posted_at=str(item.get("publication_date") or ""),
            )
        )
    return jobs


async def fetch_himalayas(client: httpx.AsyncClient, sem: asyncio.Semaphore) -> list[RawJob]:
    """Fetch remote jobs from Himalayas public API."""
    async with sem:
        resp = await client.get("https://himalayas.app/jobs/api?limit=50")
        resp.raise_for_status()
        payload: dict[str, Any] = resp.json()

    jobs: list[RawJob] = []
    for item in payload.get("jobs", []):
        title = str(item.get("title") or "").strip()
        url = str(item.get("applicationLink") or item.get("guid") or "").strip()
        if not title or not url:
            continue
        locs = item.get("locationRestrictions") or []
        loc = ", ".join(str(x) for x in locs) if isinstance(locs, list) and locs else "Worldwide"
        min_sal = item.get("minSalary")
        max_sal = item.get("maxSalary")
        curr = item.get("currency") or "USD"
        comp = f"{curr} {min_sal}-{max_sal}" if min_sal or max_sal else ""
        jobs.append(
            RawJob(
                source="himalayas",
                company=str(item.get("companyName") or "Unknown").strip(),
                title=title,
                apply_url=url,
                location=loc,
                description=clean_html(str(item.get("description") or ""), max_chars=4000),
                compensation=comp,
                posted_at=str(item.get("pubDate") or ""),
            )
        )
    return jobs


_FEED_FETCHERS = {
    "remoteok": fetch_remoteok,
    "weworkremotely": fetch_wwr,
    "remotive": fetch_remotive,
    "himalayas": fetch_himalayas,
}


async def fetch_all_feeds(
    client: httpx.AsyncClient,
    enabled_feeds: dict[str, bool],
    sem: asyncio.Semaphore,
) -> list[SourceOutcome]:
    """Fetch all enabled remote-first feeds in isolated error boundaries."""
    tasks = [
        run_isolated(name, fetcher(client, sem))
        for name, fetcher in _FEED_FETCHERS.items()
        if enabled_feeds.get(name, True)
    ]
    if not tasks:
        return []
    return list(await asyncio.gather(*tasks))
