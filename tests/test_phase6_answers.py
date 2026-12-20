import pytest

from jobpilot.apply.answers import clean_question, pick_option, question_key, rule_answer
from jobpilot.cli import main
from jobpilot.config import load_profile

CTX = dict(first="Alex", last="Example", full="Alex Example", current_company="Brightline Logistics",
           country="United States", cover_pdf="x.pdf", cover_text="Dear team")


@pytest.fixture
def profile():
    main(["init"])
    p = load_profile()
    p.candidate.linkedin = "https://linkedin.com/in/alex"
    return p


# Questions copied from the real Greenhouse / Ashby / Lever forms probed on 2026-12-17.
@pytest.mark.parametrize("q,ftype,expect", [
    ("First Name*", "text", "Alex"),
    ("Last Name*", "text", "Example"),
    ("Legal Name", "text", "Alex Example"),
    ("Full name ✱", "text", "Alex Example"),
    ("Email ✱", "email", "alex@example.com"),
    ("Phone", "tel", "+1 555 010 0000"),
    ("LinkedIn URL ✱", "text", "https://linkedin.com/in/alex"),
    ("Current company ✱", "text", "Brightline Logistics"),
    ("Current location ✱", "text", "Austin, TX"),
    ("What's the name you'd prefer us to use throughout the interview process?", "text", "Alex"),
    ("What is your current country of residence?*", "text", "United States"),
    ("Are you located in the US or Canada?*", "text", "Yes"),
    ("Country / Place of Residence*", "text", "United States"),
    ("Will you now or in the future require sponsorship for a visa to remain in your current position?*", "text", "No"),
    ("Will you now or in the future require sponsorship for a visa to remain in your current location?*", "text", "No"),
    ("We require that candidates provide proof of their legal right to work in the United States.", "radio", "Yes"),
    ("Resume/CV ✱ ATTACH RESUME/CV", "file", "FILE:resume"),
    ("Cover Letter", "file", "FILE:cover"),
    ("Gender", "select", "__DECLINE__"),
    ("Are you Hispanic/Latino?", "text", "__DECLINE__"),
    ("Veteran Status", "text", "__DECLINE__"),
])
def test_rules(profile, q, ftype, expect):
    a = rule_answer(q, ftype, profile, CTX)
    assert a is not None and a.value == expect, (q, a)


@pytest.mark.parametrize("q", [
    "What is your desired salary range for this role? ✱",
    "Have you previously worked at or consulted for GitLab?*",
    "Which US time zone do you work from? ✱",
    "Please share links of any open source projects you own or have made contributions to*",
    # Real GitLab questions that once got profile values (company name / city) by mistake:
    "Are you subject to any employment agreements and/or post-employment restrictions with your current employer?*",
    "Where do you plan on working from (for payroll tax purposes)?",
    "Do you currently live within commuting distance of our office location?",
])
def test_unknown_questions_are_not_guessed(profile, q):
    assert rule_answer(q, "text", profile, CTX) is None


def test_missing_profile_data_is_not_invented(profile):
    profile.candidate.linkedin = ""
    assert rule_answer("LinkedIn Profile", "text", profile, CTX) is None
    profile.candidate.work_authorization.needs_sponsorship = None
    assert rule_answer("Do you require visa sponsorship?", "radio", profile, CTX) is None


def test_question_key_generalizes_company():
    a = question_key("Have you previously worked at or consulted for GitLab?*", "GitLab")
    b = question_key("Have you previously worked at or consulted for Stripe?", "Stripe")
    assert a == b == "have you previously worked at or consulted for {company}"
    assert clean_question("Salary ✱") == "Salary"


def test_pick_option():
    opts = ["Select ...", "Male", "Female", "Decline to self-identify"]
    assert pick_option(opts, "__DECLINE__") == "Decline to self-identify"
    assert pick_option(["Yes, I am authorized", "No"], "Yes") == "Yes, I am authorized"
    assert pick_option(["Not sure", "Maybe"], "No") is None          # no substring yes/no guesses
    assert pick_option(["United States", "Canada"], "united states") == "United States"
    assert pick_option(["Male", "Female"], "__DECLINE__") is None     # no decline option → don't answer
