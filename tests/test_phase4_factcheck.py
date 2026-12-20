from importlib import resources

import pytest

from jobpilot.factcheck import check_cover_letter, check_resume

MASTER = resources.files("jobpilot").joinpath("templates", "resume.example.md").read_text()
EMAIL, PHONE = "alex@example.com", "+1 555 010 0000"

HONEST = """# Alex Example

Austin, TX · alex@example.com · +1 555 010 0000

## Summary

Backend software engineer with 3 years building Python and Django REST services and data pipelines on AWS, focused on API performance.

## Skills

Python, Django, PostgreSQL, Redis, AWS (Lambda, Step Functions, S3, RDS), Docker, REST APIs, FastAPI, GitHub Actions

## Experience

### Software Engineer — Brightline Logistics (Austin, TX)
*Jun 2023 – Present*

- Reduced p95 API latency from 820ms to 240ms with PostgreSQL indexing and Redis caching.
- Own 6 Django REST services that track shipments for 1,200 business customers.
- Migrated nightly batch jobs to AWS Step Functions, cutting failed runs by 70%.

### Software Engineer Intern — Pecan Analytics (Remote)
*May 2022 – Aug 2022*

- Raised pytest coverage of a legacy ETL package from 31% to 78%.

## Education

**B.S. Computer Science** — University of Texas at Dallas, 2023
"""


def test_honest_rewrite_passes():
    r = check_resume(HONEST, MASTER, EMAIL, PHONE)
    assert r.ok, r.violations


def test_master_passes_itself():
    assert check_resume(MASTER, MASTER, EMAIL, PHONE).ok


@pytest.mark.parametrize("fake,expect", [
    ("- Cut cloud costs by 35%.", "35%"),                                  # invented metric
    ("- Led a team of 12 engineers.", "12"),
    ("- Built services in Go and Kubernetes.", "skill not in your resume"),  # invented skills
    ("- Designed GraphQL gateway.", "graphql"),
    ("- Shipped features using NestJS.", "NestJS"),                        # invented tool name
])
def test_fabricated_claims_caught(fake, expect):
    tailored = HONEST.replace("## Education", fake + "\n\n## Education")
    r = check_resume(tailored, MASTER, EMAIL, PHONE)
    assert not r.ok
    assert any(expect.lower() in v.lower() for v in r.violations), r.violations


def test_invented_job_and_changed_dates_caught():
    t = HONEST.replace("### Software Engineer Intern — Pecan Analytics (Remote)",
                       "### Senior Software Engineer — Google (Remote)")
    r = check_resume(t, MASTER, EMAIL, PHONE)
    assert any("heading" in v for v in r.violations)
    t = HONEST.replace("*Jun 2023 – Present*", "*Jan 2021 – Present*")
    r = check_resume(t, MASTER, EMAIL, PHONE)
    assert any("date" in v or "2021" in v for v in r.violations)


def test_contact_details_protected():
    t = HONEST.replace("alex@example.com", "someone@example.net")
    assert any("email" in v for v in check_resume(t, MASTER, EMAIL, PHONE).violations)


def test_cover_letter_may_cite_posting_but_not_invent_numbers():
    jd = "Acme serves 40,000 merchants and uses Kubernetes and Go."
    ok_letter = ("Dear Acme hiring team, Acme serves 40,000 merchants, and I would love to help. "
                 "At Brightline I cut p95 latency from 820ms to 240ms. Alex Example")
    assert check_cover_letter(ok_letter, MASTER, jd).ok
    bad = ok_letter + " I also grew revenue by 300%."
    assert not check_cover_letter(bad, MASTER, jd).ok
