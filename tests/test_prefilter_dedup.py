"""Tests for deduplication, HTML cleaning, and deterministic pre-filtering."""

from __future__ import annotations

from pathlib import Path

from job_blow_bot.config import ProfileConfig, load_profile_config
from job_blow_bot.models import CompanyTarget, RawJob
from job_blow_bot.pipeline.dedup import canonicalize_url, deduplicate_batch, normalize_text
from job_blow_bot.pipeline.prefilter import (
    clean_html,
    compute_priority_score,
    compute_remote_openness_score,
    is_company_target_muted,
    is_geo_locked_location,
    is_job_muted,
    is_onsite_or_hybrid_location,
    normalize_mute_pattern,
    prefilter_job,
)


def test_normalize_and_url_canonicalization() -> None:
    assert normalize_text("Acme, Inc.") == "acme"
    assert normalize_text("Senior Python / AI Engineer!!") == "senior python ai engineer"

    url = "HTTPS://Boards.Greenhouse.io/acme/jobs/123/?utm_source=linkedin&ref=abc&keep=1"
    assert canonicalize_url(url) == "https://boards.greenhouse.io/acme/jobs/123?keep=1"


def test_deduplicate_batch_across_boards() -> None:
    j1 = RawJob(
        source="greenhouse:acme",
        company="Acme Inc.",
        title="Senior Python Engineer",
        apply_url="https://boards.greenhouse.io/acme/jobs/1?utm_medium=feed",
    )
    j2 = RawJob(
        source="remoteok",
        company="Acme",
        title="Senior Python Engineer",
        apply_url="https://remoteok.com/l/999",
    )
    j3 = RawJob(
        source="lever:other",
        company="OtherCo",
        title="AI Engineer",
        apply_url="https://boards.greenhouse.io/acme/jobs/1",  # same URL as j1
    )
    j4 = RawJob(
        source="ashby:cool",
        company="CoolCo",
        title="Staff Backend Engineer",
        apply_url="https://jobs.ashbyhq.com/cool/42",
    )

    unique = deduplicate_batch([j1, j2, j3, j4])
    assert len(unique) == 2
    assert unique[0].company == "Acme Inc."
    assert unique[1].company == "CoolCo"


def test_clean_html_and_prefilter() -> None:
    profile = ProfileConfig(
        filters={
            "include_title_keywords": ["python", "ai engineer"],
            "exclude_title_keywords": ["intern", "sales"],
            "hard_geo_exclude_patterns": [
                r"\bUS\s+citizens?\s+only\b",
                r"\bW-?2\s+only\b",
                r"\bsecurity\s+clearance\b",
            ],
        }
    )

    cleaned = clean_html("<p>Hello&nbsp;<b>World</b></p><script>ignore()</script>", max_chars=20)
    assert "<" not in cleaned
    assert len(cleaned) <= 20

    good = RawJob(
        source="ashby:co",
        company="Co",
        title="Senior Python Engineer",
        apply_url="https://example.com/1",
        location="Worldwide Remote",
        description="<p>B2B contractor welcome, EET overlap.</p>",
    )
    assert prefilter_job(good, profile)[0] is True

    intern = RawJob(
        source="ashby:co",
        company="Co",
        title="Python Software Intern",
        apply_url="https://example.com/2",
        description="Great internship",
    )
    ok_intern, reason_intern = prefilter_job(intern, profile)
    assert not ok_intern and "excluded_title" in reason_intern

    w2 = RawJob(
        source="indeed",
        company="USCo",
        title="Senior Python Engineer",
        apply_url="https://example.com/3",
        location="Remote",
        description="<p>Must be W2 only. No C2C or contractors.</p>",
    )
    ok_w2, reason_w2 = prefilter_job(w2, profile)
    assert not ok_w2 and "hard_geo_exclude" in reason_w2


def test_priority_scoring_and_ui_ux_vs_graphic_designer() -> None:
    profile = ProfileConfig(
        filters={
            "include_title_keywords": ["angular", "ui/ux developer", "software engineer"],
            "priority_keywords": ["angular", "ui/ux developer", "n8n", "workflow automation"],
            "exclude_title_keywords": ["graphic designer"],
        }
    )

    ui_ux_dev = RawJob(
        source="remotive",
        company="CoolCo",
        title="Senior UI/UX Developer",
        apply_url="https://example.com/uiux",
        description="Build Angular and TypeScript UI components.",
    )
    assert prefilter_job(ui_ux_dev, profile)[0] is True
    assert compute_priority_score(ui_ux_dev, profile) >= 4  # +3 title, +1 angular desc

    graphic = RawJob(
        source="remotive",
        company="CoolCo",
        title="Senior Graphic Designer",
        apply_url="https://example.com/gd",
        description="Illustrator and print branding.",
    )
    assert prefilter_job(graphic, profile)[0] is False

    # Company named 'n8n' with unrelated role must NOT get n8n priority boost,
    # and 'Linux Engineer' must NOT falsely match 'ux engineer'.
    unrelated_at_n8n = RawJob(
        source="ashby:n8n",
        company="n8n",
        title="Site Reliability Software Engineer",
        apply_url="https://example.com/sre",
        description="At n8n we build workflow automation. Manage Kubernetes clusters.",
    )
    linux_eng = RawJob(
        source="greenhouse:cloudflare",
        company="cloudflare",
        title="Senior Linux Engineer",
        apply_url="https://example.com/linux",
        description="Kernel and networking systems.",
    )
    hands_on_n8n = RawJob(
        source="remoteok",
        company="Acme",
        title="AI Automation Engineer",
        apply_url="https://example.com/auto",
        description="Build n8n workflow automation and CRM integrations.",
    )
    assert compute_priority_score(unrelated_at_n8n, profile) == 0
    assert compute_priority_score(linux_eng, profile) == 0
    assert compute_priority_score(hands_on_n8n, profile) >= 2


def test_mute_normalization_and_matching() -> None:
    assert normalize_mute_pattern("ElevenLabs") == "elevenlabs"
    assert normalize_mute_pattern("https://careers.elevenlabs.io/jobs") == "careers.elevenlabs.io"
    assert normalize_mute_pattern("www.elevenlabs.io/") == "elevenlabs.io"
    assert normalize_mute_pattern("bad; drop table") is None

    mutes = {"elevenlabs", "acme.io"}
    assert is_company_target_muted(CompanyTarget(provider="ashby", slug="elevenlabs"), mutes) is True
    assert is_company_target_muted(CompanyTarget(provider="ashby", slug="n8n"), mutes) is False

    j_ats = RawJob(
        source="ashby:elevenlabs",
        company="elevenlabs",
        title="TypeScript Engineer",
        apply_url="https://jobs.ashbyhq.com/elevenlabs/123",
    )
    j_feed = RawJob(
        source="remoteok",
        company="Eleven Labs",
        title="AI Engineer",
        apply_url="https://careers.elevenlabs.io/role/9",
    )
    j_domain = RawJob(
        source="remotive",
        company="Other Name",
        title="Angular Engineer",
        apply_url="https://jobs.acme.io/apply/1",
    )
    j_ok = RawJob(
        source="ashby:n8n",
        company="n8n",
        title="TypeScript Engineer",
        apply_url="https://jobs.ashbyhq.com/n8n/1",
    )
    assert is_job_muted(j_ats, mutes) == "elevenlabs"
    assert is_job_muted(j_feed, mutes) == "elevenlabs"
    assert is_job_muted(j_domain, mutes) == "acme.io"
    assert is_job_muted(j_ok, mutes) is None


def test_geo_locked_location_prefilter() -> None:
    for blocked in (
        "Remote, USA",
        "Remote - US",
        "Austin, TX",
        "San Francisco, CA, US",
        "London, UK",
        "Toronto, Canada",
        "Berlin, Germany",
        "LATAM",
    ):
        assert is_geo_locked_location(blocked) is True, blocked

    for allowed in (
        "Remote",
        "Worldwide",
        "Anywhere",
        "EMEA",
        "Remote (Europe)",
        "Kyiv, Ukraine",
        "Remote - US / Europe",
        "",
    ):
        assert is_geo_locked_location(allowed) is False, allowed

    profile = ProfileConfig(filters={"include_title_keywords": ["angular"]})
    us_job = RawJob(
        source="jobspy:indeed",
        company="USCo",
        title="Senior Angular Developer",
        apply_url="https://example.com/1",
        location="Remote, USA",
        description="Angular frontend",
    )
    ok, reason = prefilter_job(us_job, profile)
    assert not ok and "geo_locked_location" in reason


def test_html_css_coder_and_ui_ux_engineer_matching() -> None:
    profile = ProfileConfig(
        filters={
            "include_title_keywords": ["html/css", "html coder", "ui/ux engineer"],
            "priority_keywords": ["html/css", "html coder", "ui/ux engineer"],
        }
    )
    html_job = RawJob(
        source="remoteok",
        company="WebAgency",
        title="Senior HTML/CSS Coder",
        apply_url="https://example.com/html",
        location="Worldwide",
        description="Semantic HTML5, SCSS, responsive email & landing pages. $60k-$75k.",
    )
    ui_ux_eng = RawJob(
        source="remotive",
        company="SaaSCo",
        title="Senior UI/UX Engineer",
        apply_url="https://example.com/uiux-eng",
        location="EMEA",
        description="Build design systems and frontend UI components.",
    )
    assert prefilter_job(html_job, profile)[0] is True
    assert prefilter_job(ui_ux_eng, profile)[0] is True
    assert compute_priority_score(html_job, profile) >= 3
    assert compute_priority_score(ui_ux_eng, profile) >= 3


def test_real_profile_config_worldwide_and_contractor_filtering() -> None:
    profile = load_profile_config(Path("config/profile.yaml"))
    assert all(
        "ukraine" not in r.name.lower() and "ukraine" not in r.location.lower()
        for r in profile.jobspy.regions
    )

    us_hq_global = RawJob(
        source="remoteok",
        company="GlobalStartup",
        title="Senior Angular Developer",
        apply_url="https://example.com/global-angular",
        location="Worldwide",
        description="We are a startup based in the US hiring globally for a Senior Angular Developer.",
    )
    assert prefilter_job(us_hq_global, profile)[0] is True

    multi_region = RawJob(
        source="weworkremotely",
        company="DualCo",
        title="Angular Frontend Engineer",
        apply_url="https://example.com/us-eu",
        location="Remote - US / Europe",
        description="Build Angular and TypeScript apps. No US work authorization required.",
    )
    assert prefilter_job(multi_region, profile)[0] is True

    for blocked_desc in (
        "Angular role. Candidates must be based in the US.",
        "Angular role. Remote - US only.",
        "Angular role. W-2 only.",
        "Angular role. No contractors.",
    ):
        blocked = RawJob(
            source="jobspy:indeed",
            company="BlockedCo",
            title="Senior Angular Developer",
            apply_url="https://example.com/blocked",
            location="Remote",
            description=blocked_desc,
        )
        ok, reason = prefilter_job(blocked, profile)
        assert not ok and "hard_geo_exclude" in reason, blocked_desc


def test_prefilter_rescues_hq_location_with_worldwide_or_contractor_signal() -> None:
    profile = ProfileConfig(filters={"include_title_keywords": ["angular", "ui/ux"]})

    hq_worldwide = RawJob(
        source="ashby:co",
        company="UKCo",
        title="Senior Angular Developer",
        apply_url="https://example.com/uk-worldwide",
        location="London, UK",
        description="This is a remote worldwide role open to international engineers.",
    )
    assert prefilter_job(hq_worldwide, profile)[0] is True

    hq_b2b = RawJob(
        source="ashby:co",
        company="UKCo",
        title="Senior UI/UX Engineer",
        apply_url="https://example.com/uk-deel",
        location="London, UK",
        description="Full-time B2B contract via Deel for senior frontend UI engineers.",
    )
    assert prefilter_job(hq_b2b, profile)[0] is True

    plain_us = RawJob(
        source="jobspy:indeed",
        company="USCo",
        title="Senior Angular Developer",
        apply_url="https://example.com/us-plain",
        location="Remote, USA",
        description="Angular frontend development.",
    )
    ok, reason = prefilter_job(plain_us, profile)
    assert not ok and "geo_locked_location" in reason


def test_compute_remote_openness_score_ranking() -> None:
    worldwide_contractor = RawJob(
        source="remoteok",
        company="OpenCo",
        title="Angular Developer",
        apply_url="https://example.com/1",
        location="Worldwide",
        description="Independent contractor B2B role, work from anywhere.",
    )
    europe_only = RawJob(
        source="remotive",
        company="EuroCo",
        title="Angular Developer",
        apply_url="https://example.com/2",
        location="EMEA",
        description="Remote within Europe timezone.",
    )
    generic_remote = RawJob(
        source="ashby:co",
        company="PlainCo",
        title="Angular Developer",
        apply_url="https://example.com/3",
        location="Remote",
        description="Build modern web applications.",
    )
    assert (
        compute_remote_openness_score(worldwide_contractor)
        > compute_remote_openness_score(europe_only)
        > compute_remote_openness_score(generic_remote)
    )


def test_onsite_and_hybrid_locations_rejected_without_rescue() -> None:
    profile = ProfileConfig(filters={"include_title_keywords": ["n8n", "angular"]})

    for loc in (
        "On-site",
        "On-site | Mumbai, Maharashtra, India",
        "Hybrid - London, UK",
        "On-site | Kyiv, Ukraine",
    ):
        assert is_onsite_or_hybrid_location(loc) is True, loc
        job = RawJob(
            source="jobspy:linkedin",
            company="Navguide",
            title="AI Automation & Workflow Developer",
            apply_url="https://www.linkedin.com/jobs/view/4498508438/",
            location=loc,
            description="n8n automation role. Independent contractor and remote worldwide.",
        )
        ok, reason = prefilter_job(job, profile)
        assert not ok and "onsite_or_hybrid_location" in reason, loc
