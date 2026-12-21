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
