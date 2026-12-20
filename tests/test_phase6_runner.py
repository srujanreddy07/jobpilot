"""End-to-end filler tests against a LOCAL form (never a real employer)."""
import json
from pathlib import Path

import pytest

from jobpilot.apply import runner
from jobpilot.cli import main
from jobpilot.config import load_profile
from jobpilot.db import DB, now
from jobpilot.models import Job

FORM = Path(__file__).parent / "fixtures" / "form.html"


@pytest.fixture
def setup(tmp_path):
    main(["init"])
    p = load_profile()
    p.candidate.work_authorization.needs_sponsorship = False
    db = DB()
    jid, _ = db.upsert_job(Job(url="https://jobs.lever.co/acme/0f8a4b2e-1111-2222-3333-444455556666",
                               title="Backend Engineer", company="Acme", source="t", location="Austin, TX"))
    pdf = tmp_path / "Alex_Example_Resume.pdf"
    pdf.write_bytes(b"%PDF-1.4 test")
    db.conn.execute("INSERT INTO documents(job_id,kind,path,created_at) VALUES(?,?,?,?)", (jid, "resume_pdf", str(pdf), now()))
    db.update_job(jid, status="tailored", score=90)
    return p, db, jid


def _run(p, db, jid, live, monkeypatch):
    from playwright.sync_api import sync_playwright
    monkeypatch.setattr(runner, "posting_url", lambda job: FORM.as_uri())
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        try:
            res = runner.apply_one(db, db.get_job(jid), p, b, live=live, headed=False, log=lambda m: None)
        finally:
            b.close()
    return res


def test_unknown_required_question_parks_job(setup, monkeypatch):
    p, db, jid = setup
    assert _run(p, db, jid, True, monkeypatch) == "needs_you"
    q = db.conn.execute("SELECT question, answer FROM answers").fetchall()
    assert [r[0] for r in q] == ["What is your desired salary range for this role?"] and q[0][1] is None
    assert db.get_job(jid)["status"] == "needs_you"
    assert runner._unblocked(db, jid) is False


def test_answer_bank_then_live_submit(setup, monkeypatch):
    p, db, jid = setup
    _run(p, db, jid, True, monkeypatch)                              # parks on salary question
    db.conn.execute("UPDATE answers SET answer='$120,000 - $140,000'")
    assert runner._unblocked(db, jid) is True
    assert _run(p, db, jid, True, monkeypatch) == "submitted"
    app = db.conn.execute("SELECT * FROM applications ORDER BY id DESC LIMIT 1").fetchone()
    fields = json.loads(app["fields"])
    assert fields["Full name"] == "Alex Example"
    assert fields["Gender"] == "[declined]"
    assert fields["Country"] == "United States"
    assert "sponsorship" in " ".join(fields).lower()
    assert db.get_job(jid)["status"] == "applied"
    assert Path(app["screenshot"]).exists()


def test_shadow_never_submits(setup, monkeypatch):
    p, db, jid = setup
    db.conn.execute("INSERT INTO answers(question_key,question,answer,updated_at) VALUES(?,?,?,?)",
                    ("what is your desired salary range for this role", "salary", "$120k", now()))
    assert _run(p, db, jid, False, monkeypatch) == "shadowed"
    assert db.get_job(jid)["status"] == "shadowed"
    assert db.usage("apply") == 0


def test_posting_url_rules():
    row = lambda u, a="": {"url": u, "apply_url": a}
    assert runner.posting_url(row("https://jobs.lever.co/x/0f8a4b2e-1111-2222-3333-444455556666?src=1")) \
        == "https://jobs.lever.co/x/0f8a4b2e-1111-2222-3333-444455556666/apply"
    assert runner.posting_url(row("https://job-boards.greenhouse.io/vercel/jobs/6288853004")) \
        == "https://job-boards.greenhouse.io/vercel/jobs/6288853004"
    assert runner.posting_url(row("https://news.ycombinator.com/item?id=1", "https://jobs.ashbyhq.com/acme")) is None
    assert runner.posting_url(row("https://www.indeed.com/viewjob?jk=1")) is None


def test_gates(setup):
    p, db, jid = setup
    assert runner.gate_reasons(db, db.get_job(jid), p) == []
    p.auto_apply.min_score = 95
    assert any("score" in r for r in runner.gate_reasons(db, db.get_job(jid), p))
    (runner.paths.data_home() / "PAUSED").write_text("")
    assert any("paused" in r for r in runner.gate_reasons(db, db.get_job(jid), p))
