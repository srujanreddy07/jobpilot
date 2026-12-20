from jobpilot.jd import condense

JD = """About Acme
Acme is the world's leading platform for widgets, trusted by 10,000 customers.

About the Role
You will build backend services in Python and Go.

Requirements
- 3+ years of Python
- Experience with PostgreSQL

Compensation
The pay range is $120,000 - $150,000.

Benefits
- 401(k) matching
- Dental and vision insurance
- Unlimited PTO

Equal Opportunity
Acme is an equal opportunity employer. We do not discriminate on the basis of race, sexual orientation, gender identity...
"""


def test_condense_keeps_signal_drops_boilerplate():
    out, removed = condense(JD * 1)
    assert removed
    for keep in ("build backend services", "3+ years of Python", "PostgreSQL", "$120,000"):
        assert keep in out
    for drop in ("10,000 customers", "401(k)", "Dental", "equal opportunity employer"):
        assert drop not in out


def test_condense_caps_and_never_guts():
    assert condense("x" * 20000, 8000)[0].endswith("[…shortened]")
    weird = "Benefits\n" + "We build compilers in Rust. " * 100      # misfire: almost everything dropped
    assert "compilers" in condense(weird)[0]
