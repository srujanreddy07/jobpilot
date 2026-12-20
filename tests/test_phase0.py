import textwrap

import pytest

from jobpilot import paths
from jobpilot.cli import main
from jobpilot.config import ConfigError, load_profile
from jobpilot.db import DB
from jobpilot.models import Job, canonical_url, dedup_key, detect_ats


# ---------- URLs & dedup ----------

def test_canonical_url_strips_tracking_keeps_ids():
    a = canonical_url("http://www.Example.com/jobs/123/?utm_source=x&gh_src=abc&gh_jid=99")
    b = canonical_url("https://example.com/jobs/123?gh_jid=99")
    assert a == b
    assert "gh_jid=99" in a


def test_lever_apply_suffix_same_posting():
    assert canonical_url("https://jobs.lever.co/acme/abc-123/apply") == canonical_url("https://jobs.lever.co/acme/abc-123")


def test_dedup_key_merges_variants_but_not_different_teams():
    k1 = dedup_key("Acme, Inc.", "Sr. Software Engineer (Remote)", "Austin, TX")
    k2 = dedup_key("ACME", "Senior Software Engineer", "Austin")
    assert k1 == k2
    p = dedup_key("Acme", "Software Engineer - Payments", "Austin")
    i = dedup_key("Acme", "Software Engineer - Infra", "Austin")
    assert p != i


def test_dedup_ignores_workplace_prefix():
    # Seen live 2026-12-17: career-ops vs Indeed copy of the same Vercel job
    assert dedup_key("Vercel", "Software Engineer, Full-Stack", "Hybrid - San Francisco, New York City") == \
        dedup_key("Vercel", "Software Engineer, Full-Stack", "San Francisco, CA, USA")
    assert dedup_key("X", "SWE", "Remote") != dedup_key("X", "SWE", "")
    assert dedup_key("X", "SWE", "Remote (US) - Austin") == dedup_key("X", "SWE", "Austin, TX")


def test_detect_ats():
    assert detect_ats("https://job-boards.greenhouse.io/vercel/jobs/1") == "greenhouse"
    assert detect_ats("https://jobs.ashbyhq.com/ramp/x") == "ashby"
    assert detect_ats("https://jobs.lever.co/x/y") == "lever"
    assert detect_ats("https://www.indeed.com/viewjob?jk=1") == "indeed"


def test_remote_detected_from_location():
    assert Job(url="https://x.com/1", title="SWE", company="X", source="t", location="Remote - US").remote is True


# ---------- config ----------

def _write_profile(text: str):
    paths.ensure_dirs()
    paths.profile_path().write_text(textwrap.dedent(text))


def test_example_profile_is_valid():
    assert main(["init"]) == 0
    p = load_profile()
    assert p.search.titles


def test_typo_in_profile_is_reported():
    _write_profile("""
        candidate: {name: A, email: a@example.org}
        search: {titels: [x]}
    """)
    with pytest.raises(ConfigError) as e:
        load_profile()
    assert "search.titels: unknown setting" in str(e.value)
    assert "search.titles" in str(e.value)


def test_bad_email_and_time():
    _write_profile("""
        candidate: {name: A, email: nope}
        search: {titles: [x]}
        schedule: {time: "25:00"}
    """)
    with pytest.raises(ConfigError) as e:
        load_profile()
    msg = str(e.value)
    assert "candidate.email" in msg and "schedule.time" in msg


def test_auto_apply_threshold_must_not_be_below_tailor():
    _write_profile("""
        candidate: {name: A, email: a@example.org}
        search: {titles: [x]}
        ai: {min_score_to_tailor: 70}
        auto_apply: {min_score: 50}
    """)
    with pytest.raises(ConfigError):
        load_profile()


# ---------- db ----------

def test_upsert_dedups_across_sources_and_prefers_ats_link():
    db = DB()
    indeed = Job(url="https://www.indeed.com/viewjob?jk=abc", title="Backend Engineer", company="Acme",
                 source="indeed", location="Austin, TX", description="short")
    jid, new = db.upsert_job(indeed)
    assert new
    gh = Job(url="https://job-boards.greenhouse.io/acme/jobs/1", title="Backend Engineer", company="Acme Inc",
             source="careerops", location="Austin", description="x" * 500, salary_min=100000)
    jid2, new2 = db.upsert_job(gh)
    assert jid2 == jid and not new2
    row = db.get_job(jid)
    assert row["ats"] == "greenhouse"
    assert "greenhouse" in row["url"]
    assert row["jd_status"] == "ok" and row["salary_min"] == 100000
    assert set(__import__("json").loads(row["sources"])) == {"indeed", "careerops"}
    # the same Indeed job seen again does NOT switch back to the worse link
    db.upsert_job(indeed)
    assert "greenhouse" in db.get_job(jid)["url"]


def test_budget_and_source_health():
    db = DB()
    assert db.usage("score") == 0
    db.bump_usage("score", 3)
    assert db.usage("score") == 3
    for _ in range(5):
        db.source_failed("linkedin", "429")
    assert db.source_disabled("linkedin")
    db.source_ok("linkedin", 10)
    assert not db.source_disabled("linkedin")


def test_backup_creates_copy():
    db = DB()
    dest = db.backup()
    assert dest.exists()


def test_migrations_idempotent():
    DB().close()
    DB().close()
