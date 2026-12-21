"""Cheaper, sharper pipeline: free pre-filters, two-stage scoring, code reading, assist mode."""
import pytest

from jobpilot.filters import citizen_only, required_years, student_only


@pytest.mark.parametrize("text,yrs", [
    ("We need 5+ years of professional experience in Java.", 5),
    ("Minimum of 3 years experience with SQL.", 3),
    ("2-4 years of experience building APIs.", 2),
    ("5+ years of experience preferred; 2+ years of experience required.", 2),
    ("Founded 10+ years ago, we serve 3,000 customers.", None),
    ("New grads welcome! 0-1 years experience.", None),
])
def test_required_years(text, yrs):
    assert required_years(text) == yrs


@pytest.mark.parametrize("text", [   # real wordings from jobs the AI scored 15-35 (2026-12-20)
    "ITAR: requires US citizen or permanent resident",
    "Applicants must be a U.S. Person as defined by export control regulations.",
    "Must have an active Secret clearance.",
    "Ability to obtain a security clearance is required.",
])
def test_citizen_only(text):
    assert citizen_only(text)


def test_sponsorship_text_is_not_citizen_only():
    assert not citizen_only("We are unable to sponsor visas at this time.")
    assert not citizen_only("Must be authorized to work in the United States.")


@pytest.mark.parametrize("text", ["Must be currently enrolled in a Master's program.",
                                  "Students graduating in December 2027 or later.",
                                  "Interns must return to school after the internship."])
def test_student_only(text):
    assert student_only(text)


def test_new_grad_is_not_student_only():
    assert not student_only("Open to 2026 graduates and recent grads with 0-2 years of experience.")


@pytest.mark.parametrize("text", [   # real wordings from 80+ jobs the first version wrongly dropped
    "* Currently enrolled in and graduating by June 2026 or have completed degree programs in CS.",
    " - A 2025, 2026, or early 2027 graduate with or pursuing a B.S., M.S., or Ph.D. in Computer Science",
])
def test_grads_welcome_is_not_student_only(text):
    assert not student_only(text)


def test_decimal_years_not_misread():
    assert required_years("Approximately 1.5–2 years of relevant experience in data engineering") in (None, 1, 2)
    assert required_years("We consider 0–2 years of professional experience, including internships") is None


def test_two_stage_scoring_skips_main_model_for_clear_misfits(monkeypatch):
    from jobpilot import score as score_mod
    from jobpilot.cli import main
    from jobpilot.config import load_profile
    from jobpilot.db import DB
    from jobpilot.models import Job
    from jobpilot.score import FitScore, score_jobs

    main(["init"])
    p = load_profile()
    p.ai.daily_score_budget = 10
    p.ai.screen_model, p.ai.screen_floor, p.ai.score_model = "cheap", 30, "main"
    calls = []

    class Fake:
        name = "fake"
        def json(self, system, prompt, out, model, effort="low"):
            calls.append(model)
            s = 10 if "Android" in prompt else 75
            return FitScore(score=s, verdict="good", skills_match=8, seniority_match=7, location_match=10,
                            domain_match=6, years_required=0, sponsorship="not_mentioned",
                            strengths=[], gaps=[], red_flags=[], summary="x")
        def last_usage(self):
            return {"model": "m", "input": 1, "output": 1, "cache_read": 0, "cache_write": 0, "cost_usd": 0.0}

    db = DB()
    for i, t in enumerate(["Android Engineer", "AI Engineer"]):
        jid, _ = db.upsert_job(Job(url=f"https://jobs.lever.co/a/{i}", title=t, company=f"C{i}", source="t",
                                   location="Austin, TX", description=f"{t} Python " * 50))
        db.update_job(jid, prescore=0.6, jd_status="ok")
    monkeypatch.setattr(score_mod, "get_backend", lambda cfg: Fake())
    score_jobs(db, p, log=lambda m: None)
    assert sorted(calls) == ["cheap", "cheap", "main"]          # misfit never reaches the main model
    got = {r["title"]: r["score"] for r in db.jobs("status='scored'")}
    assert got == {"Android Engineer": 10, "AI Engineer": 75}


GH_MAIL = ("Hi Alex,\n\nCopy and paste this code into the security code field on your application: Ab3dE9xQ\n\n"
           "After you enter the code, resubmit your application.\n\nThanks,\nGreenhouse")


@pytest.mark.parametrize("subject,body,code", [
    ("Security code for your application to Acme", GH_MAIL, "Ab3dE9xQ"),
    ("Your verification code", "Your verification code is 482913. It expires in 10 minutes.", "482913"),
    ("Verify your email", "Enter this one-time code:\n\n  K7P2QX9M  \n\nIt expires soon.", "K7P2QX9M"),
    ("Interview invite", "Are you free Tuesday? Use code word pineapple.", None),
    ("Security code", "Please enter the security code field below to continue.", None),
])
def test_extract_code(subject, body, code):
    from jobpilot.mail.codes import extract_code
    assert extract_code(subject, body) == code


def test_wait_for_emailed_code_reads_only_new_mail():
    from datetime import datetime, timedelta, timezone
    from email.message import EmailMessage
    from email.utils import format_datetime
    from jobpilot.mail.codes import wait_for_emailed_code
    t0 = datetime.now(timezone.utc)

    def mail(code, when):
        m = EmailMessage()
        m["Subject"], m["Date"] = "Security code for your application", format_datetime(when)
        m.set_content(f"Copy and paste this code into the security code field on your application: {code}")
        return m.as_bytes()

    msgs = {b"1": mail("OLDc0de1", t0 - timedelta(hours=2)), b"2": mail("NEWc0de2", t0 + timedelta(seconds=20))}

    class FakeImap:
        fetched_peek = True
        def select(self, box, readonly=False): assert readonly
        def search(self, *a): return "OK", [b"1 2"]
        def fetch(self, i, what):
            assert "PEEK" in what          # never marks your mail as read
            return "OK", [(b"x", msgs[i])]

    assert wait_for_emailed_code(None, t0, minutes=0.05, poll_s=0.01, imap=FakeImap()) == "NEWc0de2"


def test_assist_with_nothing_parked(capsys):
    from jobpilot.cli import main
    main(["init"])
    assert main(["apply", "--assist"]) == 0
    assert "Nothing waiting" in capsys.readouterr().out


@pytest.mark.parametrize("text", [   # real postings (2026-12-20): both were picked as "recruiters" before
    "Accommodations for Applicants with a Disability:\nIf you require an accommodation to complete the application "
    "and recruitment process due to a disability, please email pat.lee@insure.test. This information will be held",
    "If you need assistance completing your application, contact applyassistance@corp.test.",
    "Beware of recruitment fraud. Report suspicious messages to recruiting.security@acme.test.",
])
def test_accommodation_and_help_contacts_never_used(text):
    from jobpilot.mail.contacts import from_text
    assert from_text(text, "acme.test") == []


def test_real_recruiter_in_posting_is_used():
    from jobpilot.mail.contacts import from_text
    got = from_text("Questions about the role? Reach out to our recruiter Jane at jane.doe@acme.test.", "acme.test")
    assert got and got[0][0] == "jane.doe@acme.test"


AD = ("Hi, Thank you for your interest in opportunities shared by 24-MAG. Based on your background, I wanted to share "
      "a consulting opportunity that may be a strong fit for your experience. You can review the opportunity details "
      "and apply using the link below: Application link: Remote | ML Engineer. Are you available to start soon?")


@pytest.mark.parametrize("subject,body,cat", [
    ("Remote | ML Engineer — $60–$120/hour Opportunity", AD, "other"),
    ("Interview", "Hi Sam, we'd love to schedule a call. What's your availability this week?", "interview"),
    ("Update", "Unfortunately we decided not to move forward. We regret to inform you.", "rejection"),
    ("Thanks", "Thank you for applying to Acme. We've received your application.", "received"),
])
def test_job_ads_are_not_interviews(subject, body, cat):
    from jobpilot.mail.inbox import classify_rules
    assert classify_rules(subject, body)[0] == cat


def test_restore_skills_puts_back_only_master_skills():
    from jobpilot.tailor import restore_skills
    master = "# A\n\n## Skills\n\n- **Data:** Python, SQL, Docker\n- **ML:** PyTorch\n"
    tailored = "# A\n\n## Skills\n\n- **ML:** PyTorch\n- **Data:** Python\n"
    job = "We need Python, SQL, Docker and Kubernetes."
    out, got = restore_skills(tailored, master, job)
    assert set(got) == {"SQL", "Docker"}                       # Kubernetes is not yours: never added
    assert "- **Data:** Python, SQL, Docker" in out or "- **Data:** Python, Docker, SQL" in out
    assert "Kubernetes" not in out


def test_yc_jobs_from_live_boards(monkeypatch, tmp_path):
    import json, time
    from jobpilot.cli import main
    from jobpilot.config import load_profile
    from jobpilot.sources import yc
    main(["init"])
    p = load_profile()
    p.search.titles = ["Software Engineer"]
    yc._cache_path().write_text(json.dumps({"fetched": time.time(), "boards": [
        {"name": "NewCo", "batch": "Summer 2025", "team_size": 12, "one_liner": "AI for X", "ats": "ashby", "board": "newco"},
        {"name": "OldCo", "batch": "Winter 2012", "team_size": 900, "one_liner": "", "ats": "ashby", "board": "oldco"}]}))
    calls = []

    def fake_jobs(s, ats, board):
        calls.append(board)
        return [{"title": "Software Engineer", "jobUrl": f"https://jobs.ashbyhq.com/{board}/1", "location": "NYC",
                 "descriptionPlain": "Build things.", "publishedAt": "2026-12-18T00:00:00Z"},
                {"title": "Account Executive", "jobUrl": f"https://jobs.ashbyhq.com/{board}/2"}]
    monkeypatch.setattr(yc, "_jobs_from", fake_jobs)
    jobs = yc.fetch(p, lambda m: None)
    assert calls == ["newco"]                              # funded before min_batch_year: skipped
    assert [j.title for j in jobs] == ["Software Engineer"] # off-target titles dropped
    assert jobs[0].description.startswith("[YC Summer 2025 startup")


def test_live_board_jobs_get_longer_age_window():
    from datetime import date
    from jobpilot.cli import main
    from jobpilot.config import load_profile
    from jobpilot.filters import check
    main(["init"])
    p = load_profile()
    p.search.titles = ["Software Engineer"]
    job = {"title": "Software Engineer", "company": "NewCo", "location": "New York, NY", "description": "Python",
           "posted_at": "2026-12-01", "source": "yc", "remote": 0, "salary_min": None, "salary_max": None, "ats": "ashby"}
    assert check(job, p, today=date(2026, 12, 21))[0]
    assert not check({**job, "source": "jobspy"}, p, today=date(2026, 12, 21))[0]
