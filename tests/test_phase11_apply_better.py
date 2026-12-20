"""v0.3 apply coverage: standard answers, AI-written answers, forms behind an Apply button or in an iframe,
login walls. All against LOCAL pages."""
import json
from pathlib import Path

import pytest

from jobpilot.apply import runner
from jobpilot.apply.ai_answers import is_ai_question
from jobpilot.apply.answers import rule_answer
from jobpilot.cli import main
from jobpilot.config import load_profile
from jobpilot.db import DB, now
from jobpilot.models import Job

FX = Path(__file__).parent / "fixtures"


@pytest.fixture
def setup(tmp_path):
    main(["init"])
    p = load_profile()
    p.candidate.work_authorization.needs_sponsorship = False
    p.candidate.answers.salary_expectation = "$110,000 - $130,000"
    db = DB()
    jid, _ = db.upsert_job(Job(url="https://careers.acme.test/jobs/1", title="Backend Engineer", company="Acme",
                               source="t", location="Austin, TX", description="Python, PostgreSQL. Help us move freight."))
    pdf = tmp_path / "Alex_Example_Resume.pdf"
    pdf.write_bytes(b"%PDF-1.4 test")
    db.conn.execute("INSERT INTO documents(job_id,kind,path,created_at) VALUES(?,?,?,?)", (jid, "resume_pdf", str(pdf), now()))
    db.update_job(jid, status="tailored", score=90)
    return p, db, jid


CTX = dict(first="Alex", last="Example", full="Alex Example", company="acme", resume_text="Brightline Logistics",
           country="United States")


def test_standard_answers(setup):
    p, _, _ = setup
    ans = lambda q, t="text": (rule_answer(q, t, p, CTX) or type("x", (), {"value": None})).value  # noqa: E731
    assert ans("Have you previously worked for Acme?") == "No"
    assert ans("Have you ever been employed by Brightline Logistics?", "radio") in ("No", "Yes")
    assert ans("How did you hear about this job?") == "Company careers page"
    assert ans("What are your salary expectations?") == "$110,000 - $130,000"
    assert ans("Are you at least 18 years of age?", "radio") == "Yes"
    assert ans("Are you willing to relocate?", "radio") is None            # not set → ask once
    assert ans("How many years of experience do you have with Kubernetes?") is None   # never guessed


@pytest.mark.parametrize("q,ftype,opts,ok", [
    ("Why do you want to work at Acme?", "textarea", [], True),
    ("Tell us about a project you're proud of", "textarea", [], True),
    ("What are your salary expectations?", "text", [], False),
    ("How many years of Python experience do you have?", "text", [], False),
    ("Have you ever been convicted of a felony?", "textarea", [], False),
    ("Why are you leaving?", "text", ["Growth", "Other"], False),
    ("Are you comfortable working on-site?", "textarea", [], False),
])
def test_ai_question_rules(q, ftype, opts, ok):
    assert is_ai_question(q, ftype, opts) is ok


class FakeLLM:
    name = "fake"

    def __init__(self, text):
        self.text = text

    def json(self, system, prompt, out, model, effort="low"):
        return out.model_validate({"answers": [{"question_number": 1, "answer": self.text}]})

    def last_usage(self):
        return None


def _run(p, db, jid, page, monkeypatch, live=False, llm=None):
    from playwright.sync_api import sync_playwright
    monkeypatch.setattr(runner, "posting_url", lambda job: (FX / page).as_uri())
    if llm is not None:
        monkeypatch.setattr("jobpilot.llm.get_backend", lambda cfg: llm)
    logs = []
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        try:
            res = runner.apply_one(db, db.get_job(jid), p, b, live=live, headed=False, log=logs.append)
        finally:
            b.close()
    app = db.conn.execute("SELECT * FROM applications ORDER BY id DESC LIMIT 1").fetchone()
    return res, app, logs


HONEST = "Acme moves freight, and at Brightline Logistics I worked on shipment tracking with Python and PostgreSQL."


def test_essay_answered_by_ai_and_submitted(setup, monkeypatch):
    p, db, jid = setup
    res, app, logs = _run(p, db, jid, "essay.html", monkeypatch, live=True, llm=FakeLLM(HONEST))
    assert res == "submitted", app["detail"]
    f = json.loads(app["fields"])
    assert f["Why do you want to work at Acme?"].startswith("[AI] ")
    assert f["What are your salary expectations?"] == "$110,000 - $130,000"
    assert f["Have you previously worked for Acme?"] == "No"


def test_invented_ai_answer_parks_job(setup, monkeypatch):
    p, db, jid = setup
    lie = "I led a Kubernetes migration serving 50 million users at Brightline Logistics."
    res, app, _ = _run(p, db, jid, "essay.html", monkeypatch, live=True, llm=FakeLLM(lie))
    assert res == "needs_you"
    assert db.conn.execute("SELECT COUNT(*) FROM answers WHERE question LIKE 'Why do you want%'").fetchone()[0] == 1


def test_apply_button_leads_to_form(setup, monkeypatch):
    p, db, jid = setup
    db.conn.execute("INSERT INTO answers(question_key,question,answer,updated_at) VALUES(?,?,?,?)",
                    ("what is your desired salary range for this role", "salary", "$120k", now()))
    res, app, _ = _run(p, db, jid, "landing.html", monkeypatch)
    assert res == "shadowed", app["detail"]


def test_form_inside_iframe(setup, monkeypatch):
    p, db, jid = setup
    db.conn.execute("INSERT INTO answers(question_key,question,answer,updated_at) VALUES(?,?,?,?)",
                    ("what is your desired salary range for this role", "salary", "$120k", now()))
    res, app, _ = _run(p, db, jid, "embed.html", monkeypatch)
    assert res == "shadowed", app["detail"]
    assert json.loads(app["fields"])["Full name"] == "Alex Example"


def test_login_wall_goes_to_you(setup, monkeypatch):
    p, db, jid = setup
    res, app, _ = _run(p, db, jid, "login.html", monkeypatch, live=True)
    assert res == "needs_you" and "account" in app["detail"]


def test_never_hosts_and_site_keys():
    row = lambda u, ats="other": {"url": u, "apply_url": "", "ats": ats}  # noqa: E731
    assert runner.generic_url(row("https://www.linkedin.com/jobs/view/1")) is None
    assert runner.generic_url(row("https://acme.wd5.myworkdayjobs.com/x/job/1")) is None
    assert runner.generic_url(row("https://apply.workable.com/acme/j/ABC123/")) == "https://apply.workable.com/acme/j/ABC123/"
    assert runner.site_key(row("https://apply.workable.com/acme/j/1/")) == "site:workable.com"
    assert runner.site_key(row("https://job-boards.greenhouse.io/acme/jobs/1", "greenhouse")) == "greenhouse"


def test_education_and_resume_facts(setup):
    from jobpilot.apply.answers import education, pick_option
    p, _, _ = setup
    resume = "## Experience\n### Engineer — Brightline Logistics\n\n## Education\n\n**B.S. Computer Science** — University of Texas at Dallas, 2023\n"
    ctx = dict(CTX, resume_text=resume, edu=education(resume), company="spacex")
    a = lambda q, t="text": (rule_answer(q, t, p, ctx) or type("x", (), {"value": None})).value  # noqa: E731
    assert a("School*") == "University of Texas at Dallas"
    assert a("Degree*") == "Bachelor's"
    assert a("Discipline") == "Computer Science"
    assert a("GPA (Graduate)*") == "__NA__" and a("GPA (Undergraduate)*") is None
    assert a("Active Security Clearance(s)*") == "__NONE__"
    assert a("SpaceX & SpaceXAI/SI Employment History*") == "__NONE__"
    assert a("Have you been employed by SpaceX before?", "radio") == "No"
    assert pick_option(["Select...", "N/A", "3.0-3.5"], "__NA__") == "N/A"
    assert pick_option(["None", "Secret", "Top Secret"], "__NONE__") == "None"
    assert pick_option(["3.0-3.5", "3.5-4.0"], "__NA__") is None          # no honest choice → ask you


def test_combined_education_labels(setup):
    # Real Quora (Ashby) labels that used to block on a new-grad resume.
    from jobpilot.apply.answers import education
    p, _, _ = setup
    resume = ("## Education\n\n**M.S. Information Technology** — University of New Hampshire, Manchester, NH, May 2026\n\n"
              "**Bachelor's, Computer Science Engineering (CSE)** — Bharath Institute, Chennai, 2020 – 2024\n")
    ctx = dict(CTX, resume_text=resume, edu=education(resume), company="quora")
    a = lambda q, t="text": (rule_answer(q, t, p, ctx) or type("x", (), {"value": None})).value  # noqa: E731
    assert a("Discipline/Field of Study*") == "Information Technology"
    assert a("Graduation Date or Anticipated Graduation Date*") == "May 2026"
    assert a("Expected graduation year") == "2026"
    assert a("Graduation Year") == "2026"
    assert a("Year of graduation or expected graduation date") == "2026"   # asks for a year too → year
    assert a("Date of birth") is None


def test_ashby_like_form_parks_only_on_real_question(setup, monkeypatch):
    # Regression (Quora, 2026-12-18): CSS-only "required", legend-less fieldsets and Yes/No buttons were invisible,
    # so a half-empty form was reported as fully test-filled.
    p, db, jid = setup
    res, app, _ = _run(p, db, jid, "ashby_like.html", monkeypatch)
    assert res == "needs_you", app["detail"]
    assert json.loads(app["detail"])["blocked_by"] == [runner.question_key("Which teams interest you?", "Acme")]
    opts = json.loads(db.conn.execute("SELECT options FROM answers").fetchone()[0])
    assert opts == ["Platform", "Product"]


def test_ashby_like_form_fills_after_answer(setup, monkeypatch):
    p, db, jid = setup
    _run(p, db, jid, "ashby_like.html", monkeypatch)
    db.conn.execute("UPDATE answers SET answer='Platform'")
    res, app, _ = _run(p, db, jid, "ashby_like.html", monkeypatch)
    assert res == "shadowed", app["detail"]          # reaching here means the post-fill audit found nothing empty
    f = json.loads(app["fields"])
    assert f["How did you hear about us?"] == "Company careers page"
    assert f["Will you now or in the future require sponsorship for employment visa status?"] == "No"
    assert f["Location"] == "Austin, TX"             # picked "Austin, Texas, United States" from the dropdown


def test_post_fill_audit_and_value_helpers():
    fld = lambda q, t="text", v="", req=True, opt="": dict(jp=q, type=t, question=q, value=v, required=req, name="", option=opt)  # noqa: E731
    fields = [fld("Email", v="a@b.c"), fld("Phone"), fld("Notes", req=False),
              fld("Degree", "radio", opt="BS"), fld("Degree", "radio", opt="MS"),
              fld("Sponsor?", "radio", "on", opt="No"), fld("Sponsor?", "radio", opt="Yes")]
    assert runner.unfilled_required(fields) == ["Phone", "Degree"]
    assert runner.same_value("May 2026", "05/01/2026") and runner.same_value("May 2026", "2026-05")
    assert not runner.same_value("May 2026", "06/01/2026") and not runner.same_value("May 2026", "")
    assert runner.expand_state("Manchester, NH") == "Manchester, New Hampshire"
    assert runner.expand_state("Remote") == "Remote"
