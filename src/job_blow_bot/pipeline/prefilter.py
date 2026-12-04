"""Deterministic HTML cleaning and cheap pre-LLM filtering."""

from __future__ import annotations

import functools
import html
import re
from html.parser import HTMLParser
from urllib.parse import urlparse

from job_blow_bot.config import ProfileConfig
from job_blow_bot.models import CompanyTarget, RawJob

_WHITESPACE_RE = re.compile(r"\s+")
_SKIP_TAGS = frozenset({"script", "style", "noscript"})
_MUTE_PATTERN_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_COMPACT_RE = re.compile(r"[^a-z0-9]+")
_ATS_SHARED_HOSTS = frozenset(
    {
        "jobs.ashbyhq.com",
        "boards.greenhouse.io",
        "job-boards.greenhouse.io",
        "jobs.lever.co",
        "apply.workable.com",
    }
)
_GLOBAL_OR_UKRAINE_LOC_RE = re.compile(
    r"\b(?:worldwide|anywhere|global|international|ukraine|kyiv|emea|europe|eastern\s+europe|cee|central\s+europe|eet|utc\s*\+\s*[23]|work\s+from\s+anywhere|wfa|remote\s+anywhere)\b",
    re.IGNORECASE,
)
_WORLDWIDE_OR_CONTRACTOR_SIGNAL_RE = re.compile(
    r"\b(?:remote\s+(?:worldwide|anywhere|globally|internationally)|(?:worldwide|anywhere|global|international)\s+remote|work\s+from\s+anywhere|hire\s+(?:globally|worldwide|internationally)|globally\s+distributed|open\s+to\s+(?:worldwide|global|international|emea|europe|ukraine)|b2b\s+contract(?:or)?|independent\s+contractor|international\s+contractor|contractor\s+agreement|deel|oyster\s*hr|employer\s+of\s+record)\b",
    re.IGNORECASE,
)
_OPENNESS_WORLDWIDE_RE = re.compile(
    r"\b(?:worldwide|anywhere|work\s+from\s+anywhere|global\s+remote|international\s+remote|hire\s+globally)\b",
    re.IGNORECASE,
)
_OPENNESS_CONTRACTOR_RE = re.compile(
    r"\b(?:b2b|independent\s+contractor|contractor|freelance|deel|employer\s+of\s+record)\b",
    re.IGNORECASE,
)
_OPENNESS_EUROPE_RE = re.compile(
    r"\b(?:emea|europe|eastern\s+europe|cee|eet|utc\s*\+\s*[23])\b",
    re.IGNORECASE,
)
_US_STATE_LOC_RE = re.compile(
    r",\s*(?:AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|MT|NE|NV|NH|NJ|NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY|DC)\b"
)
_LOCKED_COUNTRY_LOC_RE = re.compile(
    r"\b(?:USA|U\.S\.A?\.|United\s+States|US|Canada|United\s+Kingdom|UK|England|Scotland|Ireland|Australia|New\s+Zealand|India|Singapore|Japan|South\s+Korea|Brazil|Mexico|Argentina|Colombia|LATAM|Latin\s+America|APAC|North\s+America|Americas|Germany|France|Spain|Italy|Netherlands|Sweden|Norway|Denmark|Finland|Switzerland|Austria|Belgium|Portugal|Poland|Czech(?:ia)?|Romania|Israel)\b",
    re.IGNORECASE,
)
_ONSITE_OR_HYBRID_LOC_RE = re.compile(
    r"\b(?:on-?site|in-?office|hybrid)\b",
    re.IGNORECASE,
)


def is_onsite_or_hybrid_location(location: str) -> bool:
    """Return True if a listed location explicitly indicates On-site, In-office, or Hybrid."""
    loc = (location or "").strip()
    if not loc:
        return False
    loc_lower = loc.lower()
    if loc_lower.startswith(("on-site", "onsite", "in-office", "hybrid")):
        return True
    return bool(_ONSITE_OR_HYBRID_LOC_RE.search(loc)) and "remote" not in loc_lower


def is_geo_locked_location(location: str) -> bool:
    """Return True if a listed location clearly restricts the role outside Ukraine/worldwide."""
    loc = (location or "").strip()
    if not loc:
        return False
    if is_onsite_or_hybrid_location(loc):
        return True
    if _GLOBAL_OR_UKRAINE_LOC_RE.search(loc):
        return False
    return bool(_US_STATE_LOC_RE.search(loc) or _LOCKED_COUNTRY_LOC_RE.search(loc))


class _TextExtractor(HTMLParser):
    """Streaming HTML text extractor with zero DOM tree allocation."""

    def __init__(self, char_budget: int) -> None:
        super().__init__(convert_charrefs=False)
        self._budget = char_budget
        self._parts: list[str] = []
        self._total = 0
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() in _SKIP_TAGS:
            self._skip_depth += 1

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in _SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0 or self._total >= self._budget:
            return
        if data:
            self._parts.append(data)
            self._total += len(data)

    def handle_entityref(self, name: str) -> None:
        if self._skip_depth == 0 and self._total < self._budget:
            val = html.unescape(f"&{name};")
            self._parts.append(val)
            self._total += len(val)

    def handle_charref(self, name: str) -> None:
        if self._skip_depth == 0 and self._total < self._budget:
            val = html.unescape(f"&#{name};")
            self._parts.append(val)
            self._total += len(val)

    def get_text(self) -> str:
        return " ".join(self._parts)


def clean_html(raw: str, max_chars: int = 4000) -> str:
    """Strip HTML tags via streaming HTMLParser, collapse whitespace, and truncate cleanly."""
    if not raw:
        return ""
    unescaped = html.unescape(raw)
    if "<" in unescaped and ">" in unescaped:
        extractor = _TextExtractor(char_budget=max_chars + 250)
        extractor.feed(unescaped)
        extractor.close()
        text = extractor.get_text()
    else:
        text = unescaped
    normalized = _WHITESPACE_RE.sub(" ", text).strip()
    if len(normalized) > max_chars:
        return normalized[: max_chars - 3].rstrip() + "..."
    return normalized


@functools.lru_cache(maxsize=16)
def _compile_patterns(patterns: tuple[str, ...]) -> tuple[re.Pattern[str], ...]:
    compiled: list[re.Pattern[str]] = []
    for pat in patterns:
        try:
            compiled.append(re.compile(pat, re.IGNORECASE))
        except re.error:
            continue
    return tuple(compiled)


def prefilter_job(job: RawJob, profile: ProfileConfig, clean_desc: str | None = None) -> tuple[bool, str]:
    """Apply fast deterministic title/keyword/hard-geo filters before Gemini triage."""
    title_lower = job.title.lower()

    for kw in profile.filters.exclude_title_keywords:
        if kw.lower() in title_lower:
            return False, f"excluded_title:{kw}"

    if is_onsite_or_hybrid_location(job.location):
        return False, f"onsite_or_hybrid_location:{job.location}"

    desc_text = clean_desc if clean_desc is not None else clean_html(
        job.description, max_chars=profile.triage.max_description_chars
    )

    if is_geo_locked_location(job.location):
        if not _WORLDWIDE_OR_CONTRACTOR_SIGNAL_RE.search(f"{job.title} | {desc_text}"):
            return False, f"geo_locked_location:{job.location}"

    include_kws = profile.filters.include_title_keywords
    if include_kws:
        haystack = f"{title_lower} {desc_text[:1200].lower()}"
        if not any(kw.lower() in haystack for kw in include_kws):
            return False, "missing_target_keywords"

    geo_text = f"{job.title} | {job.location} | {desc_text}"
    for pattern in _compile_patterns(tuple(profile.filters.hard_geo_exclude_patterns)):
        if pattern.search(geo_text):
            return False, f"hard_geo_exclude:{pattern.pattern}"

    return True, "passed"


@functools.lru_cache(maxsize=32)
def _compile_keyword_patterns(keywords: tuple[str, ...]) -> tuple[tuple[str, re.Pattern[str]], ...]:
    compiled: list[tuple[str, re.Pattern[str]]] = []
    for kw in keywords:
        cleaned = kw.strip().lower()
        if cleaned:
            compiled.append(
                (cleaned, re.compile(rf"(?<![a-z0-9]){re.escape(cleaned)}(?![a-z0-9])"))
            )
    return tuple(compiled)


def compute_priority_score(job: RawJob, profile: ProfileConfig) -> int:
    """Rank jobs matching priority_keywords with token boundaries in title (+3) or description (+1)."""
    priority_kws = profile.filters.priority_keywords
    if not priority_kws:
        return 0
    title_lower = job.title.lower()
    desc_lower = job.description.lower()
    is_n8n_employer = job.company.strip().lower() == "n8n"
    score = 0
    for kw_lower, pattern in _compile_keyword_patterns(tuple(priority_kws)):
        if pattern.search(title_lower):
            score += 3
        elif pattern.search(desc_lower):
            # Avoid boosting unrelated internal roles at n8n solely from company boilerplate
            if is_n8n_employer and kw_lower in ("n8n", "workflow automation"):
                continue
            score += 1
    return score


def compute_remote_openness_score(job: RawJob) -> int:
    """Rank jobs mentioning worldwide remote (+2), contractor/B2B (+2), or Europe/EMEA (+1)."""
    text = f"{job.location} | {job.title} | {job.description[:2000]}"
    score = 0
    if _OPENNESS_WORLDWIDE_RE.search(text):
        score += 2
    if _OPENNESS_CONTRACTOR_RE.search(text):
        score += 2
    if _OPENNESS_EUROPE_RE.search(text):
        score += 1
    return score


def compact_company_key(company: str) -> str:
    """Normalize company string to lowercase alphanumeric key (e.g. 'Eleven Labs' -> 'elevenlabs')."""
    return _COMPACT_RE.sub("", (company or "").lower())


def normalize_mute_pattern(raw: str) -> str | None:
    """Normalize a company name, ATS slug, URL, or domain into a safe mute pattern."""
    text = (raw or "").strip().lower()
    if not text:
        return None
    if "://" in text:
        parsed = urlparse(text)
        text = parsed.hostname or ""
    elif "/" in text:
        text = text.split("/", 1)[0]
    if text.startswith("www."):
        text = text[4:]
    text = text.strip(".")
    if not _MUTE_PATTERN_RE.fullmatch(text):
        return None
    return text


def _matches_mute(candidate: str, muted_patterns: set[str]) -> str | None:
    cand_lower = (candidate or "").strip().lower()
    if not cand_lower:
        return None
    cand_compact = compact_company_key(cand_lower)
    for pat in muted_patterns:
        if cand_lower == pat or (cand_compact and cand_compact == compact_company_key(pat)):
            return pat
    return None


def is_company_target_muted(
    company: CompanyTarget, muted_patterns: set[str]
) -> bool:
    """Return True if an ATS CompanyTarget matches any active mute pattern."""
    if not muted_patterns:
        return False
    return bool(
        _matches_mute(company.slug, muted_patterns)
        or _matches_mute(company.display_name, muted_patterns)
    )


def is_job_muted(job: RawJob, muted_patterns: set[str]) -> str | None:
    """Return matched mute pattern if job's company, ATS source, or URL/domain is muted."""
    if not muted_patterns:
        return None

    matched = _matches_mute(job.company, muted_patterns)
    if matched:
        return matched

    if ":" in job.source:
        slug = job.source.split(":", 1)[1]
        matched = _matches_mute(slug, muted_patterns)
        if matched:
            return matched

    parsed = urlparse((job.apply_url or "").strip())
    host = (parsed.hostname or "").lower()
    if host:
        if host.startswith("www."):
            host = host[4:]
        for pat in muted_patterns:
            if "." in pat:
                if host == pat or host.endswith(f".{pat}"):
                    return pat
            else:
                labels = [lbl for lbl in host.split(".") if lbl]
                if pat in labels:
                    return pat

        if host in _ATS_SHARED_HOSTS:
            path_parts = [p.lower() for p in parsed.path.split("/") if p]
            if path_parts:
                matched = _matches_mute(path_parts[0], muted_patterns)
                if matched:
                    return matched

    return None
