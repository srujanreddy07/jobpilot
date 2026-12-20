"""Inbox + outreach against an in-memory fake mailbox and SMTP server (no real mail)."""
from datetime import datetime, timedelta
from email.message import EmailMessage

import pytest

from jobpilot.cli import main
from jobpilot.config import load_profile
from jobpilot.db import DB, now
from jobpilot.mail import contacts as C, inbox, outreach
from jobpilot.mail.inbox import classify_rules
from jobpilot.models import Job


def mk(uid, frm, subject, body, mid=None, in_reply_to=None):
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = frm, "alex@example.com", subject
    m["Message-ID"] = mid or f"<m{uid}@test>"
    m["Date"] = "Thu, 17 Dec 2026 10:00:00 -0600"
    if in_reply_to:
        m["In-Reply-To"] = in_reply_to
    m.set_content(body)
    return uid, m.as_bytes()


class FakeIMAP:
    def __init__(self, msgs):
        self.msgs = dict(msgs)
        self.readonly = None
        self.fetched_bodies = []

    def select(self, box, readonly=False):
        self.readonly = readonly
        return "OK", [b"1"]

    def response(self, name):
        return name, [b"42"]

    def uid(self, cmd, *args):
        if cmd == "SEARCH":
            crit = args[-1]
            lo = int(crit.split()[1].split(":")[0]) if crit.startswith("UID") else 1
            return "OK", [" ".join(str(u) for u in sorted(self.msgs) if u >= lo).encode()]
        ids = [int(x) for x in args[0].split(",")]
        out = []
        for u in ids:
            raw = self.msgs[u]
            if "HEADER" in args[1]:
                out.append((f"{u} (UID {u} BODY[HEADER] {{1}}".encode(), raw.split(b"\n\n")[0] + b"\n\n"))
            else:
                self.fetched_bodies.append(u)
                out.append((f"{u} (UID {u} BODY[] {{1}}".encode(), raw))
            out.append(b")")
        return "OK", out


class FakeSMTP:
    def __init__(self):
        self.sent = []

    def send_message(self, msg):
        self.sent.append(msg)


@pytest.fixture
def env():
    main(["init"])
    p = load_profile()
    p.email.enabled = True
    p.candidate.email = "alex@example.com"
    p.email.imap_host, p.email.smtp_host, p.email.smtp_port = "imap.example.com", "smtp.example.com", 465
    p.outreach.enabled = True
    db = DB()

    def job(company, title, status, url, desc="We build things in Python.", score=85):
        jid, _ = db.upsert_job(Job(url=url, title=title, company=company, source="t", location="Remote", description=desc))
        db.update_job(jid, status=status, score=score)
        return jid
    return p, db, job


@pytest.mark.parametrize("subject,body,cat", [
    ("Your application to Acme", "Thank you for applying to Acme! We've received your application.", "received"),
    ("Acme - next steps", "We'd love to schedule a 30 minute phone screen. Please share your availability.", "interview"),
    ("Update on your application", "Thank you for interviewing with us. Unfortunately, we have decided to move forward with other candidates.", "rejection"),
    ("Acme coding challenge", "Please complete the HackerRank assessment within 5 days.", "assessment"),
    ("Offer", "We are pleased to extend an offer for the Backend Engineer role.", "offer"),
    ("Hello", "Unfortunately I missed your call - can we schedule a time tomorrow?", "interview"),
])
def test_rules(subject, body, cat):
    assert classify_rules(subject, body)[0] == cat


def test_inbox_sync_forward_only_and_private(env):
    p, db, job = env
    a = job("Acme", "Backend Engineer", "applied", "https://job-boards.greenhouse.io/acme/jobs/1")
    w = job("Widgetly", "Software Engineer", "tailored", "https://widgetly.wd5.myworkdayjobs.com/x/job/1")
    imap = FakeIMAP([
        mk(1, "Acme Recruiting <no-reply@greenhouse-mail.io>", "Acme - let's talk",
           "Hi Alex, we'd love to schedule a call about the Backend Engineer role at Acme."),
        mk(2, "Acme <no-reply@greenhouse-mail.io>", "Thanks for applying to Acme",
           "Thank you for applying to Acme. We've received your application."),          # late receipt: must NOT undo interview
        mk(3, "Widgetly Talent <talent@widgetly.test>", "Application received - Software Engineer",
           "Thank you for your application to Widgetly."),                               # you applied manually on Workday
        mk(4, "Mom <mom@family.test>", "Dinner Sunday?", "Are you coming?"),               # personal: never stored / fetched
        mk(5, "Sam <sam@bigco.test>", "Exciting new role", "Hi Alex, I'm a recruiter at BigCo and your background looks like a great fit for an open role."),
    ])
    st = inbox.sync(db, p, log=lambda m: None, imap=imap)
    assert imap.readonly is True
    assert 4 not in imap.fetched_bodies
    assert db.get_job(a)["status"] == "interview"
    assert db.get_job(w)["status"] == "applied"
    assert db.conn.execute("SELECT COUNT(*) FROM applications WHERE job_id=? AND detail='confirmed by email'", (w,)).fetchone()[0] == 1
    cats = dict(db.conn.execute("SELECT from_addr, category FROM emails").fetchall())
    assert "mom@family.test" not in cats and cats["sam@bigco.test"] == "recruiter_inbound"
    assert any("interview" in a_ for a_ in st["alerts"])
    # Second sync: nothing re-processed
    st2 = inbox.sync(db, p, log=lambda m: None, imap=imap)
    assert st2["checked"] == 0


def test_rejection_never_overrides_offer(env):
    p, db, job = env
    j = job("Acme", "Backend Engineer", "offer", "https://job-boards.greenhouse.io/acme/jobs/2")
    inbox.sync(db, p, log=lambda m: None, imap=FakeIMAP([
        mk(1, "x@acme.test", "Acme update", "Unfortunately we have decided to move forward with other candidates at Acme.")]))
    assert db.get_job(j)["status"] == "offer"


def test_contact_rules():
    found = C.from_text("Questions? Email our recruiter Jane at jane@acme.test or accommodations@acme.test. "
                        "Privacy: privacy@acme.test, apply via careers@acme.test", "acme.test")
    emails = [e for e, _, _ in found]
    assert emails[0] == "jane@acme.test"                                   # recruiter context ranks first
    assert "careers@acme.test" in emails
    assert not {"accommodations@acme.test", "privacy@acme.test"} & set(emails)


class FakeLLM:
    name = "fake"

    def __init__(self, body):
        self.body = body

    def json(self, system, prompt, out, model, effort="low"):
        return out(subject="Backend Engineer - Python + Postgres", body=self.body)

    def last_usage(self):
        return None


HONEST = ("I applied for the Backend Engineer role. At Brightline Logistics I worked with Python and PostgreSQL. "
          "Would you have 15 minutes, or could you forward this to the hiring manager?\n"
          "If you're not the right person for this, no worries - I won't follow up more than once.")


def _setup_outreach(env, desc="Apply by emailing our recruiter Jane at jane@acme.test. Python, PostgreSQL."):
    p, db, job = env
    j = job("Acme", "Backend Engineer", "applied", "https://job-boards.greenhouse.io/acme/jobs/3", desc=desc)
    return p, db, j


def test_draft_mode_never_sends(env, monkeypatch):
    p, db, j = _setup_outreach(env)
    st = outreach.run_outreach(db, p, FakeLLM(HONEST), log=lambda m: None, web=False)
    assert st["drafted"] == 1 and st["sent"] == 0
    o = db.conn.execute("SELECT * FROM outreach").fetchone()
    assert o["to_email"] == "jane@acme.test" and o["status"] == "draft" and o["body"].startswith("Hi Jane,")


def test_invented_claims_block_the_draft(env):
    p, db, j = _setup_outreach(env)
    lie = HONEST.replace("Python and PostgreSQL", "Kubernetes at 10M requests/sec")
    st = outreach.run_outreach(db, p, FakeLLM(lie), log=lambda m: None, web=False)
    assert st["drafted"] == 0


def test_auto_send_gates_and_single_followup(env, monkeypatch):
    p, db, j = _setup_outreach(env)
    p.outreach.mode = "auto"
    monkeypatch.setattr(outreach, "_in_window", lambda profile, at=None: True)
    smtp = FakeSMTP()
    monkeypatch.setattr("jobpilot.mail.account.Account.smtp", lambda self: smtp)
    st = outreach.run_outreach(db, p, FakeLLM(HONEST), log=lambda m: None, web=False)
    assert st["sent"] == 1 and "jane@acme.test" in str(smtp.sent[0]["To"])
    # second run: same company is in cooldown → nothing new
    j2 = env[2]("Acme", "Data Engineer", "applied", "https://job-boards.greenhouse.io/acme/jobs/4",
                desc="email jane@acme.test")
    outreach.run_outreach(db, p, FakeLLM(HONEST), log=lambda m: None, web=False)
    assert len(smtp.sent) == 1
    # follow-up when due, exactly once, threaded
    db.conn.execute("UPDATE outreach SET followup_due=? WHERE status='sent'", ((datetime.now() - timedelta(days=1)).isoformat(),))
    outreach.send_followups(db, p, smtp=smtp, log=lambda m: None)
    outreach.send_followups(db, p, smtp=smtp, log=lambda m: None)
    assert len(smtp.sent) == 2 and smtp.sent[1]["In-Reply-To"] == smtp.sent[0]["Message-ID"]


def test_reply_stops_followup_and_bounce_blocks_address(env, monkeypatch):
    p, db, j = _setup_outreach(env)
    p.outreach.mode = "auto"
    monkeypatch.setattr(outreach, "_in_window", lambda profile, at=None: True)
    smtp = FakeSMTP()
    monkeypatch.setattr("jobpilot.mail.account.Account.smtp", lambda self: smtp)
    outreach.run_outreach(db, p, FakeLLM(HONEST), log=lambda m: None, web=False)
    sent_id = smtp.sent[0]["Message-ID"]
    inbox.sync(db, p, log=lambda m: None, imap=FakeIMAP([
        mk(1, "Jane <jane@acme.test>", "Re: Backend Engineer", "Thanks Alex! Happy to chat - are you free Tuesday?",
           in_reply_to=sent_id)]))
    o = db.conn.execute("SELECT * FROM outreach").fetchone()
    assert o["status"] == "replied"
    db.conn.execute("UPDATE outreach SET followup_due=?", ((datetime.now() - timedelta(days=1)).isoformat(),))
    assert outreach.send_followups(db, p, smtp=smtp, log=lambda m: None) == 0
    assert db.get_job(j)["status"] == "interview"


def test_inbound_reply_is_always_a_draft(env, monkeypatch):
    p, db, _ = env
    p.outreach.mode = "auto"
    monkeypatch.setattr(outreach, "_in_window", lambda profile, at=None: True)
    smtp = FakeSMTP()
    monkeypatch.setattr("jobpilot.mail.account.Account.smtp", lambda self: smtp)
    inbox.sync(db, p, log=lambda m: None, imap=FakeIMAP([
        mk(1, "Sam Lee <sam@bigco.test>", "Exciting new role", "I'm a recruiter at BigCo; your background looks like a great fit.")]))
    outreach.run_outreach(db, p, None, log=lambda m: None, web=False)
    o = db.conn.execute("SELECT * FROM outreach WHERE kind='inbound_reply'").fetchone()
    assert o["status"] == "draft" and o["body"].startswith("Hi Sam,") and not smtp.sent
