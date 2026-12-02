"""Job normalization, URL canonicalization, and SHA-256 deduplication."""

from __future__ import annotations

import hashlib
import re
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from job_blow_bot.models import RawJob

_CORP_SUFFIX_RE = re.compile(r"\b(inc|llc|ltd|limited|corp|corporation|gmbh|plc)\b", re.IGNORECASE)
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")
_TRACKING_PARAM_PREFIXES = ("utm_",)
_TRACKING_PARAMS = {"ref", "source", "gh_src", "lever-source", "lever-origin", "fbclid", "gclid"}


def normalize_text(text: str) -> str:
    """Normalize company or title strings for cross-board deduplication."""
    lowered = text.lower().strip()
    without_corp = _CORP_SUFFIX_RE.sub(" ", lowered)
    return _NON_ALNUM_RE.sub(" ", without_corp).strip()


def canonicalize_url(url: str) -> str:
    """Canonicalize an http/https job URL by stripping tracking query params."""
    raw = url.strip()
    parsed = urlparse(raw)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return raw.lower()

    kept_params = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=True)
        if not k.lower().startswith(_TRACKING_PARAM_PREFIXES) and k.lower() not in _TRACKING_PARAMS
    ]
    cleaned_path = parsed.path.rstrip("/") or "/"
    return urlunparse(
        (
            parsed.scheme.lower(),
            parsed.netloc.lower(),
            cleaned_path,
            "",
            urlencode(kept_params),
            "",
        )
    )


def compute_hashes(job: RawJob) -> tuple[str, str]:
    """Compute (dedup_hash, url_hash) for cross-board and URL deduplication."""
    norm_company = normalize_text(job.company)
    norm_title = normalize_text(job.title)
    canon_url = canonicalize_url(job.apply_url)

    dedup_key = f"{norm_company}|{norm_title}" if (norm_company and norm_title) else canon_url
    dedup_hash = hashlib.sha256(dedup_key.encode("utf-8")).hexdigest()
    url_hash = hashlib.sha256(canon_url.encode("utf-8")).hexdigest()
    return dedup_hash, url_hash


def deduplicate_batch(jobs: list[RawJob]) -> list[RawJob]:
    """Deduplicate a batch of RawJob items in-place preserving first occurrence."""
    seen_dedup: set[str] = set()
    seen_url: set[str] = set()
    unique: list[RawJob] = []

    for job in jobs:
        dedup_hash, url_hash = compute_hashes(job)
        if dedup_hash in seen_dedup or url_hash in seen_url:
            continue
        job.dedup_hash = dedup_hash
        job.url_hash = url_hash
        seen_dedup.add(dedup_hash)
        seen_url.add(url_hash)
        unique.append(job)

    return unique
