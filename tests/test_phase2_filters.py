from datetime import date

import pytest

from jobpilot.cli import main
from jobpilot.config import load_profile
from jobpilot.filters import check, infer_level, location_ok_us, says_no_sponsorship
from jobpilot.prescore import extract_skills, prescore


@pytest.fixture
def profile():
    main(["init"])
    return load_profile()


@pytest.mark.parametrize("loc,ok", [
    ("Austin, TX", True),
    ("San Francisco, CA, USA", True),
    ("Remote - United States", True),
    ("Remote · United States · Canada", True),          # himalayas style, US eligible
    ("Remote · Canada", False),
    ("London, United Kingdom", False),
    ("Bengaluru, India", False),
    ("Remote", True),                                    # unknown → pass
    ("", True),
    ("Hybrid - San Francisco, New York City", True),
    ("Atlanta, GA", True),
    ("Tbilisi, Georgia", True),   # ambiguous Georgia: unknown → pass (only filter on evidence)
    ("Toronto, ON", False),
    ("Worldwide", True),
    ("US Only", True),
    ("Remote (EMEA)", False),
])
def test_us_location(loc, ok):
    assert location_ok_us(loc)[0] is ok, loc


def test_levels():
    assert infer_level("Senior Software Engineer") == "senior"
    assert infer_level("Software Engineer II") == "mid"
    assert infer_level("Software Engineer I") == "entry"
    assert infer_level("Staff Engineer") == "staff"
    assert infer_level("Engineering Manager") == "manager"
    assert infer_level("Software Engineer Intern") == "intern"
    assert infer_level("Software Engineer") == "mid"


def test_sponsorship_detection():
    assert says_no_sponsorship("We are unable to sponsor visas for this role.")
    assert says_no_sponsorship("Candidates must be authorized to work without the need for current or future visa sponsorship.")
    assert says_no_sponsorship("Must be a U.S. citizen.")
    assert not says_no_sponsorship("We sponsor H-1B visas and welcome international applicants.")


def _job(**kw):
    base = dict(title="Backend Engineer", company="Acme", location="Austin, TX", posted_at=None, remote=None,
                salary_max=None, description="")
    base.update(kw)
    return base


def test_check_rules(profile):
    today = date(2026, 12, 17)
    assert check(_job(), profile, today)[0]
    assert not check(_job(title="Office Manager"), profile, today)[0]
    assert not check(_job(posted_at="2026-11-01"), profile, today)[0]
    assert not check(_job(location="Berlin, Germany"), profile, today)[0]
    # seen live: location says US, title says LATAM
    assert not check(_job(title="Python Go Backend Engineer ( LATAM )", location="Remote · United States"), profile, today)[0]
    assert not check(_job(title="Backend Engineer - India", location="Remote"), profile, today)[0]
    assert check(_job(title="Backend Engineer (US/Canada)", location="Remote"), profile, today)[0]
    assert check(_job(title="Backend Engineer - Payments", location="Remote"), profile, today)[0]
    profile.search.min_salary = 120000
    assert not check(_job(salary_max=90000), profile, today)[0]
    assert check(_job(salary_max=None), profile, today)[0]          # unknown salary passes
    profile.search.blacklist_companies = ["acme"]
    assert "blacklisted" in check(_job(), profile, today)[1]


def test_sponsorship_filter_only_when_opted_in(profile):
    jd = "We will not sponsor visas."
    assert check(_job(description=jd), profile)[0]
    wa = profile.candidate.work_authorization
    wa.needs_sponsorship, wa.filter_no_sponsorship_jobs = True, True
    assert not check(_job(description=jd), profile)[0]


def test_years_required():
    from jobpilot.prescore import years_required
    assert years_required("You have 8+ years of professional software experience.") == 8
    assert years_required("3-5 years of backend experience; 2+ years experience with AWS") == 2
    assert years_required("5 years of hands-on experience building APIs") == 5
    assert years_required("We were founded 10 years ago.") is None
    assert years_required("") is None


def test_seniority_penalty(profile):
    profile.candidate.years_experience = 3
    jd = "Python Django PostgreSQL AWS Docker. 8+ years of software engineering experience."
    staff = _job(title="Staff Backend Engineer", description=jd)
    mid = _job(title="Backend Engineer", description=jd.replace("8+", "2+"))
    cand = extract_skills(open(profile.candidate.resume_path()).read())
    s_staff, d = prescore(staff, profile, cand)
    s_mid, _ = prescore(mid, profile, cand)
    assert d["years_required"] == 8 and d["seniority_factor"] < 1
    assert s_mid > s_staff * 2


def test_skill_extraction_and_prescore(profile):
    jd = ("We use Python, Django and PostgreSQL on AWS. Experience with Kubernetes and Go is a plus. "
          "You'll go to meetings and work with React.")
    s = extract_skills(jd)
    assert {"python", "django", "postgresql", "aws", "kubernetes", "react"} <= s
    good = _job(description=jd, posted_at=date.today().isoformat())
    bad = _job(title="Backend Engineer", description="Required: COBOL, mainframe, Fortran, Pascal and SAP ABAP. "
               "Experience with Salesforce Apex and Oracle Forms.")
    cand = extract_skills(open(profile.candidate.resume_path()).read())
    s_good, detail = prescore(good, profile, cand)
    s_bad, _ = prescore(bad, profile, cand)
    assert s_good > s_bad
    assert "python" in detail["matched"]
