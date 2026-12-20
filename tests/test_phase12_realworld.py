"""Fixes from the 2026-12-20 real-world re-test (7 real jobs, test mode) + ATS checks."""
from pathlib import Path

import pytest

from jobpilot.apply.answers import pick_option, rule_answer
from jobpilot.ats import keyword_coverage, read_back
from jobpilot.cli import main
from jobpilot.config import load_profile
from jobpilot.render import render_pdf

CTX = dict(first="Alex", last="Example", full="Alex Example", current_company="Brightline Logistics",
           country="United States", cover_pdf="x.pdf", cover_text="Dear team")


@pytest.fixture
def profile():
    main(["init"])
    p = load_profile()
    p.candidate.answers.onsite_ok = True
    p.candidate.work_authorization.status = "F-1 OPT"
    p.candidate.work_authorization.needs_sponsorship = True
    return p


def test_in_person_question_uses_onsite_answer(profile):
    # Anthropic's real question (stopped the run before this fix).
    a = rule_answer("Are you open to working in-person in one of our offices 25% of the time?*", "select", profile, CTX)
    assert a and a.value == "Yes"


@pytest.mark.parametrize("q", ["U.S. Work Authorization Status*", "Visa Status", "Work authorization type",
                               "Immigration status", "What is your current visa type"])
def test_work_authorization_status_dropdown(profile, q):
    a = rule_answer(q, "select", profile, CTX)
    assert a and a.value == "F-1 OPT", q


def test_status_rule_does_not_steal_sponsorship_questions(profile):
    a = rule_answer("Will you now or in the future require visa sponsorship?", "select", profile, CTX)
    assert a and a.value == "Yes"


def test_status_left_for_you_when_profile_empty(profile):
    profile.candidate.work_authorization.status = ""
    assert rule_answer("U.S. Work Authorization Status*", "select", profile, CTX) is None


@pytest.mark.parametrize("options,expect", [
    (["U.S. Citizen", "Green Card Holder", "F-1 Student Visa (OPT)", "H-1B"], "F-1 Student Visa (OPT)"),
    (["Citizen", "F-1 OPT", "F-1 CPT"], "F-1 OPT"),
    (["Citizen", "F-1 (OPT)", "F-1 OPT STEM extension"], None),   # ambiguous -> ask you, never guess
])
def test_status_option_matching(options, expect):
    assert pick_option(options, "F-1 OPT") == expect


MD = """# Alex Example

Austin, TX · alex@example.com · +1 555 010 0000

## Experience

### Data Engineer — Brightline Logistics

2024 – Present

- Built Python and SQL pipelines on Airflow; cut a nightly job from 40 to 9 minutes.

## Projects

### Fine-tuning study

- Fine-tuned a Llama model with LoRA and evaluated it with pytest-based evals.
"""


def test_read_back_passes_on_a_real_render(tmp_path):
    pdf = render_pdf(MD, tmp_path / "r.pdf", one_page=True)
    rb = read_back(pdf, MD, "alex@example.com", "+1 555 010 0000")
    assert rb.ok, rb.problems
    assert rb.word_coverage >= 0.97


def test_read_back_flags_lost_content(tmp_path):
    pdf = render_pdf(MD, tmp_path / "r.pdf", one_page=True)
    longer = MD + "\n## Skills\n\n- Kubernetes, Terraform\n"     # text the PDF does not contain
    rb = read_back(pdf, longer, "alex@example.com", "+1 555 010 0000")
    assert not rb.ok and any("Skills" in p for p in rb.problems)
    rb2 = read_back(pdf, MD, "wrong@example.com")
    assert not rb2.ok and any("email" in p for p in rb2.problems)


def test_read_back_reports_unreadable_pdf(tmp_path):
    bad = tmp_path / "bad.pdf"
    bad.write_bytes(b"not a pdf")
    assert not read_back(bad, MD).ok


def test_keyword_coverage_separates_unused_from_real_gaps():
    jd = "We want Python, SQL, Kubernetes, LoRA fine-tuning and Airflow experience."
    master = MD
    tailored = MD.replace("on Airflow", "")
    cov = keyword_coverage(jd, tailored, master)
    assert "python" in cov.covered and "sql" in cov.covered and "lora" in cov.covered
    assert cov.unused == ["airflow"]          # you have it; this version dropped it
    assert cov.missing == ["kubernetes"]      # a real gap: never added for you
    assert 0 < cov.score < 1


# --- accept_agreements (opt-in) -------------------------------------------------------------------
REAL_AGREEMENTS = [   # copied from the real forms that stopped on 2026-12-20
    "I acknowledge by submitting an application for this role that I accept and agree to Benchling's "
    "Global Applicant Privacy Policy which may be accessed on the link below",
    "AI Policy for Application*",
    "Please read the arbitration agreement below*",
    "Agreement to Arbitrate*",
    "I understand that all employees for this position will be expected to be available for meetings "
    "during Quora's coordination hours (Mon-Fri 9am-3pm Pacific Time).",
]


@pytest.mark.parametrize("q", REAL_AGREEMENTS)
def test_agreements_accepted_only_when_opted_in(profile, q):
    profile.candidate.answers.accept_agreements = False
    assert rule_answer(q, "checkbox", profile, CTX) is None
    profile.candidate.answers.accept_agreements = True
    a = rule_answer(q, "checkbox", profile, CTX)
    assert a and a.value == "__AGREE__", q


@pytest.mark.parametrize("q", ["Would you accept a salary of $60,000?", "Do you agree with remote-first culture?",
                               "Are you open to working in-person 25% of the time?"])
def test_agreement_rule_does_not_grab_normal_questions(profile, q):
    profile.candidate.answers.accept_agreements = True
    a = rule_answer(q, "select", profile, CTX)
    assert a is None or a.value != "__AGREE__", q


def test_agree_option_picking():
    assert pick_option(["Yes, I have read and agree", "No"], "__AGREE__") == "Yes, I have read and agree"
    assert pick_option(["I agree", "I do not agree"], "__AGREE__") == "I agree"
    assert pick_option(["I acknowledge"], "__AGREE__") == "I acknowledge"
    assert pick_option(["Option A", "Option B"], "__AGREE__") is None      # unclear -> ask you


def test_signature_box_gets_full_name(profile):
    profile.candidate.answers.accept_agreements = True
    a = rule_answer("By submitting, type your full name as your signature", "text", profile, CTX)
    assert a and a.value == "Alex Example"


def test_status_maps_to_employer_scope_options():
    from jobpilot.apply.answers import status_choice
    opts = ["Can work for any employer", "Can work for current employer", "Seeking work authorization"]  # Benchling, real
    assert status_choice(opts, "F-1 OPT") == "Can work for any employer"
    assert status_choice(opts, "STEM OPT") == "Can work for any employer"
    assert status_choice(opts, "H-1B") == "Can work for current employer"
    assert status_choice(opts, "") is None
    assert status_choice(["Yes", "No"], "F-1 OPT") is None


def test_company_specific_answer_is_not_reused_elsewhere(tmp_path):
    from jobpilot.apply.runner import _bank, company_key
    from jobpilot.db import DB
    db = DB(tmp_path / "t.db")
    with db.tx():
        db.conn.execute("INSERT INTO answers(question_key,question,answer,updated_at) VALUES(?,?,?,?)",
                        (company_key("why {company}", "Anthropic"), "Why Anthropic?", "Anthropic is the best.", "t"))
        db.conn.execute("INSERT INTO answers(question_key,question,answer,updated_at) VALUES(?,?,?,?)",
                        ("preferred language", "Preferred language?", "Python for {company}", "t"))
    assert _bank(db, "why {company}", "Anthropic") == "Anthropic is the best."
    assert _bank(db, "why {company}", "Google") is None              # never reuse another company's answer
    assert _bank(db, "preferred language", "Google") == "Python for Google"   # general answers still reused


GREENHOUSE_REACT_SELECT = """<html><body><form>
<label id="q1-label" for="q1">Do you require visa sponsorship? *</label>
<div><div class="select__control"><div class="select__value-container select__value-container--has-value">
<div class="select__single-value">Yes</div>
<div class="select__input-container" data-value=""><input class="select__input" id="q1" role="combobox"
 aria-required="true" aria-labelledby="q1-label" value="" type="text"></div></div></div></div>
<label id="q2-label" for="q2">Are you open to relocation? *</label>
<div><div class="select__control"><div class="select__value-container">
<div class="select__placeholder">Select...</div>
<div class="select__input-container"><input class="select__input" id="q2" role="combobox"
 aria-required="true" aria-labelledby="q2-label" value="" type="text"></div></div></div></div>
</form></body></html>"""


def test_filled_react_select_is_not_reported_empty():
    # Copied from Greenhouse's live markup (2026-12-20): the chosen option sits in .select__single-value.
    from playwright.sync_api import sync_playwright
    from jobpilot.apply.runner import _scan, unfilled_required
    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page()
        pg.set_content(GREENHOUSE_REACT_SELECT)
        fs = {f["id"]: f for f in _scan(pg)}
        b.close()
    assert fs["q1"]["value"] == "Yes"
    assert fs["q2"]["value"] == ""                      # placeholder is not a value
    missing = unfilled_required(list(fs.values()))
    assert any("relocation" in m for m in missing) and not any("sponsorship" in m for m in missing)


def test_work_address_is_text_not_yes(profile):
    # Anthropic, real: a text box that mentions relocating must not get the relocation "Yes".
    profile.candidate.answers.willing_to_relocate = True
    q = 'what is the address from which you plan on working? if you would need to relocate, please type "relocating".'
    a = rule_answer(q, "text", profile, CTX)
    assert a and a.value not in ("Yes", "No") and profile.candidate.location in a.value
    assert rule_answer("are you open to relocation for this role?", "select", profile, CTX).value in ("Yes", "No")


def test_heading_tail_may_be_dropped_but_not_changed():
    from jobpilot.factcheck import _headings
    m = "### B.Tech, CS — Bharath Institute | GPA: 8.97 / 10.0\n### Data Scientist — Artdai\n"
    assert _headings("### B.Tech, CS — Bharath Institute\n") <= _headings(m)
    assert not (_headings("### B.Tech, CS — IIT Bombay\n") <= _headings(m))


def test_italic_date_line_still_goes_right():
    from jobpilot.render import md_to_html
    h = md_to_html("### M.S. — UNH\n\n*May 2026*\n\n### Intern — Walmart\n\n*Project: Inventory*\n")
    assert 'class="when">May 2026<' in h and "<em>Project: Inventory</em>" in h


def test_factcheck_false_alarms_from_new_resume():
    from jobpilot.factcheck import check_resume
    master = ("# A\n\n+1 555-010-1234\n\n### Data Scientist — Acme\n\n2025\n\n- Built a 3-phase pipeline for LLM evals in AI.\n\n"
              "### B.Tech — Uni | GPA: 8.97 / 10.0\n\n2020 – 2024\n")
    ok = master.replace("Built a 3-phase pipeline", "Built data pipelines and a 3-phase pipeline") \
               .replace("for LLM evals", "for generative AI (LLM) evals")
    assert check_resume(ok, master, "a@b.c", "+1 555 010 1234").violations == []
    bad = master.replace("LLM evals", "LLM evals on Kubernetes")
    assert any("kubernetes" in v for v in check_resume(bad, master, "a@b.c", "+1 555 010 1234").violations)
    phone = master.replace("+1 555-010-1234", "+1 555-999-0000")
    assert any("phone" in v for v in check_resume(phone, master, "a@b.c", "+1 555 010 1234").violations)


def test_sync_links_restores_master_links():
    from jobpilot.tailor import sync_links
    master = ("# A B\n\nUnited States · [LinkedIn](https://linkedin.com/in/x) · [GitHub](https://github.com/x)\n\n"
              "### [JobPilot: Agent](https://github.com/x/jobpilot) — Python\n\n- did it\n")
    ai = "# A B\n\nUnited States · linkedin.com/in/x\n\n### JobPilot: Agent — Python, Claude\n\n- did it better\n"
    out = sync_links(ai, master)
    assert "[LinkedIn](https://linkedin.com/in/x) · [GitHub](https://github.com/x)" in out
    assert "### [JobPilot: Agent](https://github.com/x/jobpilot) — Python, Claude" in out
    assert "did it better" in out
    assert sync_links(out, master) == out          # idempotent


GH_CODE_PAGE = """<html><body><form><p>A verification code was sent to someone@example.com. To submit your application,
enter the 8-character code to confirm you're a human.</p>
<div>""" + "".join(f'<input maxlength="1" id="c{i}">' for i in range(8)) + """</div>
<button type="submit">Submit application</button></form></body></html>"""


def test_email_code_prompt_detected_and_entered():
    from playwright.sync_api import sync_playwright
    from jobpilot.apply.runner import code_prompt_visible, enter_code
    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page()
        pg.set_content(GH_CODE_PAGE)
        assert code_prompt_visible(pg)
        enter_code(pg, "AB12CD34")
        got = "".join(pg.locator(f"#c{i}").input_value() for i in range(8))
        pg.set_content("<html><body><p>Thank you for applying.</p></body></html>")
        assert not code_prompt_visible(pg)
        b.close()
    assert got == "AB12CD34"


def test_wait_for_code_reads_and_removes_file(tmp_path, monkeypatch):
    from jobpilot.apply import runner
    f = tmp_path / "verification_code.txt"
    monkeypatch.setattr(runner, "code_file", lambda: f)
    import threading
    threading.Timer(0.5, lambda: f.write_text(" ab12 cd34\n")).start()
    assert runner.wait_for_code(lambda m: None, minutes=1) == "ab12cd34"
    assert not f.exists()


def test_fillable_sites_are_scored_and_tailored_first(profile, tmp_path):
    from jobpilot.db import DB
    from jobpilot.models import Job
    from jobpilot.score import candidates
    db = DB(tmp_path / "t.db")
    ids = {}
    for ats, url in (("indeed", "https://www.indeed.com/viewjob?jk=1"),
                     ("greenhouse", "https://job-boards.greenhouse.io/acme/jobs/1")):
        jid, _ = db.upsert_job(Job(url=url, title="AI Engineer", company=ats, source="t"))
        ids[ats] = jid
        with db.tx():
            db.conn.execute("UPDATE jobs SET ats=?, jd_status='ok', prescore=0.5, status='new' WHERE id=?", (ats, jid))
    profile.ai.min_prescore_for_ai = 0
    assert candidates(db, profile, 5)[0]["id"] == ids["greenhouse"]
    profile.search.prefer_ats = []
    assert {r["id"] for r in candidates(db, profile, 5)} == set(ids.values())


def test_email_code_sites_are_not_waited_for_by_default(profile):
    assert profile.auto_apply.wait_for_email_code is False      # fully automatic: never block on you


def test_state_question_from_profile_location(profile, tmp_path):
    from jobpilot.apply.runner import plan
    from jobpilot.db import DB
    profile.candidate.location = "Manchester, NH"
    f = {"jp": "jp1", "type": "select-one", "tag": "select", "role": "", "name": "st", "value": "",
         "question": "In what state are you currently located?*", "required": True, "option": "",
         "options": ["Alabama", "New Hampshire", "New Jersey", "Outside of the US"]}
    acts, missing = plan([f], {"company": "Protective", "id": "x"}, profile, DB(tmp_path / "t.db"), CTX)
    assert not missing and acts[0]["answer"].value == "New Hampshire"


def test_workable_unlabelled_uploads(profile, tmp_path):
    # Real Workable markup (2026-12-20): both uploads are labelled "SVGs not supported by this browser."
    from jobpilot.apply.runner import plan
    from jobpilot.db import DB
    base = {"tag": "input", "role": "", "value": "", "option": "", "options": [], "id": ""}
    avatar = {**base, "jp": "a", "type": "file", "name": "avatar", "required": False,
              "question": "SVGs not supported by this browser.", "accept": ".jpg,.png,image/png"}
    resume = {**base, "jp": "r", "type": "file", "name": "resume", "required": True,
              "question": "SVGs not supported by this browser.", "accept": ".pdf,.doc,.docx,application/pdf"}
    acts, missing = plan([avatar, resume], {"company": "Uster", "id": "x"}, profile, DB(tmp_path / "t.db"), CTX)
    assert not missing
    assert [a["field"]["jp"] for a in acts] == ["r"] and acts[0]["answer"].value == "FILE:resume"


@pytest.mark.parametrize("q", ["were you referred by a current employee? if yes, please enter their name",
                               "were you referred by an employee?"])
def test_referral_is_no(profile, q):
    assert rule_answer(q, "text", profile, CTX).value == "No"


def test_how_did_you_hear_not_treated_as_referral(profile):
    a = rule_answer("how did you hear about us? (referral, job board, other)", "text", profile, CTX)
    assert a is None or a.value != "No"


def test_phone_reformatted_by_widget_counts_as_kept():
    from jobpilot.apply.runner import same_value
    assert same_value("+1 555 010 1234", "(555) 010-1234")
    assert same_value("+1 555 010 1234", "+15550101234")
    assert not same_value("+1 555 010 1234", "(555) 010-9999")
    assert not same_value("+1 555 010 1234", "")


def test_select_all_that_apply_ticks_each_choice():
    from playwright.sync_api import sync_playwright
    from jobpilot.apply.runner import _scan, _fill_one as fill_one
    opts = ["T-SQL/SQL Server", "Python", "Power BI", "DAX", "Snowflake", "None of these"]
    html = "<form><fieldset><legend>Which of these have you used? *</legend>" + "".join(
        f'<label><input type="checkbox" name="t" value="{o}">{o}</label>' for o in opts) + "</fieldset></form>"
    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page()
        pg.set_content(html)
        members = [f for f in _scan(pg) if f["type"] == "checkbox"]
        act = {"field": members[0], "members": members, "options": [m["option"] for m in members],
               "answer": type("A", (), {"value": "Python || Power BI || DAX"})()}
        err = fill_one(pg, act, {})
        ticked = [m["option"] for m in _scan(pg) if m["type"] == "checkbox" and m["value"]]
        bad = fill_one(pg, {**act, "answer": type("A", (), {"value": "Python || Kubernetes"})()}, {})
        b.close()
    assert err is None and ticked == ["Python", "Power BI", "DAX"]
    assert bad and "Kubernetes" in bad


def test_ended_job_is_not_current_company():
    from jobpilot.apply.runner import _current_company, _recent_company
    ended = "# A\n\n## Work Experience\n\n### Data Scientist — Artdai\n\nMay 2026 – November 2026\n\n- x\n"
    now = ended.replace("November 2026", "Present")
    assert _current_company(ended) is None and _recent_company(ended) == "Artdai"
    assert _current_company(now) == "Artdai"


def _job(desc="", lo=None, hi=None):
    return {"description": desc, "salary_min": lo, "salary_max": hi, "company": "Acme", "id": "x"}


def test_salary_ask_is_5k_below_posted_max(profile):
    from jobpilot.apply.runner import salary_ask
    profile.candidate.answers.salary_expectation = "$80,000 - $100,000"
    # real Protective wording (2026-12-20)
    d = "Protective's targeted compensation for this position is $70k-$110k. Actual salaries may vary."
    assert salary_ask(_job(d), profile) == "$105,000"
    assert salary_ask(_job("", 120000, 150000), profile) == "$145,000"
    assert salary_ask(_job("", 100000, 103000), profile) == "$100,000"          # never below the bottom
    assert salary_ask(_job("We are a $5B company with 10,000 customers."), profile) == "$80,000 - $100,000"


def test_optional_location_left_blank_required_filled(profile, tmp_path):
    from jobpilot.apply.runner import plan
    from jobpilot.db import DB
    profile.candidate.location = "Manchester, NH"
    base = {"tag": "input", "role": "", "value": "", "option": "", "options": [], "id": "", "name": "", "accept": ""}
    opt = {**base, "jp": "a", "type": "text", "required": False, "question": "Current location"}
    req = {**base, "jp": "b", "type": "text", "required": True, "question": "Current location *"}
    reloc = {**base, "jp": "c", "type": "select-one", "tag": "select", "required": False,
             "question": "Are you open to relocation?", "options": ["Yes", "No"]}
    profile.candidate.answers.willing_to_relocate = True
    acts, _ = plan([opt, req, reloc], {"company": "Acme", "id": "x", "description": "", "salary_min": None,
                                       "salary_max": None}, profile, DB(tmp_path / "t.db"), CTX)
    assert [a["field"]["jp"] for a in acts] == ["b", "c"]
