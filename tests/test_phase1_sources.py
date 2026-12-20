import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from jobpilot.config import load_profile
from jobpilot.cli import main
from jobpilot.db import DB
from jobpilot.models import Job
from jobpilot.sources import careerops, discover
from jobpilot.sources._http import html_to_text, parse_salary
from jobpilot.titles import matches_any, title_ok

CAREER_OPS = Path("~/projects/career-ops").expanduser()


@pytest.fixture
def profile():
    main(["init"])
    return load_profile()


# ---------- titles ----------

def test_title_rules():
    assert matches_any("Senior Backend Engineer", ["backend"])
    assert matches_any("Full-Stack Engineer", ["Full Stack"])
    assert matches_any("Fullstack Developer", ["Full Stack"])
    assert matches_any("Staff AI Engineer", ["AI"])
    assert not matches_any("Maintenance Technician", ["AI"])
    assert title_ok("Software Engineer Intern", ["Software Engineer"], ["word:Intern"])[0] is False
    assert title_ok("Software Engineer, Internal Tools", ["Software Engineer"], ["word:Intern"])[0] is True


# ---------- parsing helpers ----------

def test_parse_salary():
    assert parse_salary("$170k - $200k") == (170000, 200000)
    assert parse_salary("211400-290600 USD") == (211400, 290600)
    assert parse_salary("$120,000 – $150,000 a year") == (120000, 150000)
    assert parse_salary("401k match, 3 days") == (None, None)
    assert parse_salary("10,000 customers") == (None, None)
    assert parse_salary("50,000 users. Salary $120k-$140k") == (120000, 140000)
    assert parse_salary("Founded 2015") == (None, None)


def test_html_to_text():
    t = html_to_text("<p>Hello&nbsp;<b>world</b></p><ul><li>Python</li><li>SQL</li></ul>")
    assert "Hello world" in t and "- Python" in t


def test_pipeline_parser_matches_real_careerops_format():
    line = ("- [ ] https://jobs.ashbyhq.com/ramp/34413f8d | Ramp | Software Engineer, Security, Cloud | "
            "New York, NY (HQ) · Remote (US) | 211400-290600 USD | posted: 2026-04-07")
    d = careerops.parse_pipeline("# Pipeline\n\n## Pending\n\n" + line)
    rec = d["https://jobs.ashbyhq.com/ramp/34413f8d"]
    assert rec["company"] == "Ramp" and rec["title"].startswith("Software Engineer")
    assert rec["salary"] == "211400-290600 USD" and rec["posted"] == "2026-04-07"
    # degraded format (fewer columns) must not crash
    assert careerops.parse_pipeline("- [ ] https://x.io/1 | Acme")["https://x.io/1"]["title"] == ""


@pytest.mark.skipif(not (CAREER_OPS / "validate-portals.mjs").exists() or not shutil.which("node"),
                    reason="career-ops not installed")
def test_generated_portals_pass_careerops_validator(profile, tmp_path):
    f = tmp_path / "portals.yml"
    f.write_text(yaml.safe_dump(careerops.build_portals(profile), sort_keys=False))
    r = subprocess.run(["node", "validate-portals.mjs", "--file", str(f)], cwd=CAREER_OPS,
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr


def test_blacklist_table(profile):
    profile.search.blacklist_companies = ["Globex", "A|B"]
    md = careerops.build_blacklist(profile)
    assert "| Globex |" in md and "| A B |" in md


# ---------- runner isolation (PLAN R1) ----------

def test_failing_source_does_not_break_run(profile, monkeypatch):
    def good(p, log):
        return [Job(url="https://jobs.lever.co/acme/1", title="Backend Engineer", company="Acme",
                    source="good", location="Remote - US"),
                Job(url="https://jobs.lever.co/acme/2", title="Office Manager", company="Acme", source="good")]

    def bad(p, log):
        raise RuntimeError("HTTP 429 blocked")

    monkeypatch.setattr("jobpilot.sources.enabled_sources", lambda p: {"good": good, "bad": bad})
    db = DB()
    stats = discover(profile, db, log=lambda m: None)
    assert stats["sources"]["good"]["status"] == "ok"
    assert stats["sources"]["bad"]["status"] == "error"
    assert stats["new"] == 1 and stats["dropped_title"] == 1   # Office Manager not a target title
    # running again: no duplicates
    stats = discover(profile, db, log=lambda m: None)
    assert stats["new"] == 0
    assert db.conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 1


def test_hn_parsing(profile, monkeypatch):
    from jobpilot.sources import apis
    story = {"hits": [{"objectID": "100", "title": "Ask HN: Who is hiring? (December 2026)"}]}
    comments = {"hits": [
        {"objectID": "101", "parent_id": 100, "created_at": "2026-12-02T10:00:00Z",
         "comment_text": "Acme Robotics | Senior Backend Engineer | Austin, TX | ONSITE | $150k-$190k<p>We build robots. "
                         'Apply: <a href="https:&#x2F;&#x2F;acme.example&#x2F;jobs">https://acme.example/jobs</a>'},
        {"objectID": "102", "parent_id": 101, "comment_text": "reply, not a job | Backend Engineer"},
        {"objectID": "103", "parent_id": 100, "comment_text": "Globex | Office Manager | NYC"},
    ]}
    monkeypatch.setattr(apis, "get_json", lambda s, url, params=None: story if "search_by_date" in url else comments)
    jobs = apis.hn_whos_hiring(profile, print)
    assert len(jobs) == 1
    j = jobs[0]
    assert j.company == "Acme Robotics" and j.title == "Senior Backend Engineer"
    assert j.salary_min == 150000 and j.apply_url == "https://acme.example/jobs"
