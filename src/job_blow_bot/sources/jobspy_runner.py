"""Isolated subprocess entrypoint for python-jobspy scraping.

Runs in a short-lived child process so pandas/numpy memory (~90-120 MB) is
completely released back to the OS before Gemini triage runs.
"""

from __future__ import annotations

import json
import re
import sys
from typing import Any

_LINKEDIN_JOB_ID_RE = re.compile(
    r"linkedin\.com/jobs/view/(?:[^/?#]*-)?(\d+)", re.IGNORECASE
)


def _safe_str(val: Any) -> str:
    if val is None:
        return ""
    text = str(val)
    return "" if text.lower() == "nan" else text.strip()


def _parse_is_remote(val: Any) -> bool | None:
    """Parse JobSpy is_remote flag handling bool, numpy.bool_, None, and NaN."""
    if val is None:
        return None
    text = str(val).strip().lower()
    if text == "true":
        return True
    if text == "false":
        return False
    return None


def _extract_linkedin_detail_url(site: str, *urls: str) -> str:
    """Return LinkedIn public guest jobPosting endpoint URL when a LinkedIn job ID is present."""
    if site != "linkedin":
        return ""
    for url in urls:
        if not url:
            continue
        match = _LINKEDIN_JOB_ID_RE.search(url)
        if match:
            return f"https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{match.group(1)}"
    return ""


def main() -> int:
    try:
        from jobspy import scrape_jobs
    except ImportError:
        print("python-jobspy is not installed; skipping JobSpy phase.", file=sys.stderr)
        return 0

    raw_cfg = sys.stdin.read().strip()
    cfg: dict[str, Any] = json.loads(raw_cfg) if raw_cfg else {}

    sites = cfg.get("sites") or ["indeed", "linkedin", "glassdoor", "google"]
    search_terms = cfg.get("search_terms") or ["Remote Software Engineer"]
    regions = cfg.get("regions") or [{"name": "Worldwide", "location": "Remote", "country_indeed": "USA"}]
    results_wanted = int(cfg.get("results_wanted", 15))
    hours_old = int(cfg.get("hours_old", 24))
    proxies = cfg.get("proxies") or None
    site_counts: dict[str, int] = {str(s): 0 for s in sites}
    skipped_non_remote = 0

    for site in sites:
        for region in regions:
            for term in search_terms:
                try:
                    df = scrape_jobs(
                        site_name=[site],
                        search_term=term,
                        location=region.get("location", "Remote"),
                        country_indeed=region.get("country_indeed", "USA"),
                        results_wanted=results_wanted,
                        hours_old=hours_old,
                        is_remote=True,
                        proxies=proxies,
                        verbose=0,
                    )
                    if df is None or df.empty:
                        continue
                    for record in df.to_dict(orient="records"):
                        apply_url = _safe_str(record.get("job_url_direct") or record.get("job_url"))
                        title = _safe_str(record.get("title"))
                        if not apply_url or not title:
                            continue
                        remote_flag = _parse_is_remote(record.get("is_remote"))
                        if remote_flag is False:
                            skipped_non_remote += 1
                            continue
                        raw_loc = _safe_str(record.get("location"))
                        if raw_loc:
                            location = raw_loc
                        elif remote_flag is True:
                            location = "Remote"
                        else:
                            location = ""
                        min_amt = _safe_str(record.get("min_amount"))
                        max_amt = _safe_str(record.get("max_amount"))
                        curr = _safe_str(record.get("currency"))
                        comp = f"{curr} {min_amt}-{max_amt}".strip() if (min_amt or max_amt) else ""
                        payload = {
                            "source": f"jobspy:{site}",
                            "company": _safe_str(record.get("company")) or "Unknown",
                            "title": title,
                            "apply_url": apply_url,
                            "location": location,
                            "description": _safe_str(record.get("description")),
                            "compensation": comp,
                            "posted_at": _safe_str(record.get("date_posted")),
                            "detail_url": _extract_linkedin_detail_url(
                                str(site), _safe_str(record.get("job_url")), apply_url
                            ),
                        }
                        sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
                        sys.stdout.flush()
                        site_counts[str(site)] = site_counts.get(str(site), 0) + 1
                except Exception as exc:
                    print(
                        f"JobSpy warning [{site}/{region.get('name')}]: {type(exc).__name__}: {exc}",
                        file=sys.stderr,
                    )
    summary = " ".join(f"{s}={cnt}" for s, cnt in site_counts.items())
    print(f"JobSpy summary: {summary} skipped_non_remote={skipped_non_remote}", file=sys.stderr)
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
