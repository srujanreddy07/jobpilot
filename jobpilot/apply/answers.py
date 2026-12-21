"""Decide what to put in each application-form field (PLAN R15).

Policy:
  - Known personal fields (name, email, phone, links, location, resume) → from the profile.
  - Work authorization / sponsorship → from the profile; if unset there, ask the user.
  - EEO / demographic questions → ALWAYS "decline to self-identify" (never answered for you).
  - Anything else: the answer bank (questions you've answered before) — otherwise, if the field
    is required, the application is parked in "Needs you" with the question; optional unknown
    fields are left blank.
Never guesses. Every answer records where it came from.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

_MARKERS = re.compile(r"[*✱]|\(required\)|\boptional\b", re.I)


def clean_question(q: str) -> str:
    q = _MARKERS.sub(" ", q or "")
    return " ".join(q.split()).strip(" :?") + ("?" if (q or "").strip().endswith("?") else "")


def question_key(q: str, company: str = "") -> str:
    """Normalized key so the same question at another company reuses your answer:
    'Have you previously worked at GitLab?' → 'have you previously worked at {company}'."""
    k = clean_question(q).lower()
    if company:
        for variant in {company.lower(), company.lower().split()[0]} if company.strip() else set():
            if len(variant) > 2:
                k = k.replace(variant, "{company}")
    k = re.sub(r"[^a-z0-9{} ]+", " ", k)
    return " ".join(k.split())[:200]


@dataclass
class Answer:
    value: str              # text to type / option to pick / "FILE:resume" / "FILE:cover"
    source: str             # profile | rule | bank | eeo
    sensitive: bool = False


_EEO = re.compile(r"\b(gender|sex\b|race|ethnic|hispanic|latin[oax]|veteran|disabilit|sexual orientation|"
                  r"transgender|pronoun|lgbt|military status)", re.I)
_DECLINE = re.compile(r"decline|don.?t wish|do not wish|prefer not|not to (answer|say|disclose)|choose not", re.I)


def _yn(v: bool | None) -> str | None:
    return None if v is None else ("Yes" if v else "No")


def education(resume: str) -> dict:
    """Pull school / degree / major / year from the resume's Education section (no AI)."""
    m = re.search(r"^#+\s*education\b(.*?)(?=^#+\s|\Z)", resume or "", re.I | re.M | re.S)
    sec = m.group(1) if m else ""
    out = {"school": "", "degree": "", "major": "", "year": "", "date": "", "levels": set()}
    if not sec.strip():
        return out
    line = next((ln for ln in sec.splitlines() if ln.strip()), "")
    plain = re.sub(r"[*_`]", "", line).strip("-• ").strip()
    deg = re.search(r"(?<![A-Za-z])(B\.?\s?S\.?c?|B\.?\s?A\.?|B\.?\s?E\.?|B\.?\s?Tech|Bachelor\w*|M\.?\s?S\.?c?|M\.?\s?A\.?|MBA|"
                    r"M\.?\s?Eng|Master\w*|Ph\.?\s?D\.?|Doctor\w*|Associate\w*)(?![A-Za-z])", plain, re.I)
    if deg:
        d = deg.group(1).lower().replace(".", "").replace(" ", "")
        out["degree"] = ("Doctorate" if d.startswith(("ph", "doc")) else "Bachelor's" if d[0] == "b" else
                         "Master's" if d[0] == "m" else "Associate's")
        after = plain[deg.end():]
        mm = re.match(r"\s*(?:degree\s*)?(?:(?:of|in)\s+)?(?:(?:science|arts|engineering)\s+(?:in|of)\s+)?([A-Za-z][A-Za-z &]{1,60}?)\s*(?:[—–,|(]|\s-\s|$)",
                      after, re.I)
        if mm and not re.search(r"universit|college|institute", mm.group(1), re.I):
            out["major"] = mm.group(1).strip()
    for t in re.split(r"\s*[—–|,]\s*|\s+-\s+", plain):
        if re.search(r"universit|college|institute|school|polytechnic|academy", t, re.I):
            out["school"] = t.strip()
            break
    y = re.findall(r"\b(19[6-9]\d|20[0-4]\d)\b", plain)
    out["year"] = y[-1] if y else ""
    mo = re.findall(r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?\s+((?:19|20)\d\d)\b", plain, re.I)
    out["date"] = f"{mo[-1][0].title()} {mo[-1][1]}" if mo and mo[-1][1] == out["year"] else ""
    low = sec.lower()
    for lvl, rx in (("bachelor", r"\bb\.?s\b|\bb\.?a\b|bachelor|b\.?sc|b\.?tech"), ("master", r"\bm\.?s\b|master|\bmba\b|m\.?sc"),
                    ("doctorate", r"ph\.?d|doctor")):
        if re.search(rx, low):
            out["levels"].add(lvl)
    return out


_AGREEMENT = re.compile(r"privacy (policy|notice)|arbitrat|terms (and|&) conditions|terms of (use|service)|"
                        r"\bai (use )?policy|\battest\b|certify that|by (submitting|applying)|"
                        r"^(i |we )?(acknowledge|agree|consent|understand|have read|certify|confirm)\b|"
                        r"\b(agreement|acknowledg(e)?ment|consent form)\b", re.I)
_AGREE_OPTION = re.compile(r"^\s*(yes\b|i (have read and )?(agree|accept|acknowledge|understand|consent|certify|confirm)|"
                           r"agree|accept|acknowledged?|understood|confirm)", re.I)


def rule_answer(question: str, ftype: str, profile, ctx: dict) -> Answer | None:
    """ctx: first, last, full, resume_pdf, cover_pdf, cover_text, current_company, country"""
    q = clean_question(question).lower()
    c = profile.candidate
    wa = c.work_authorization

    if ftype == "file":
        if re.search(r"autofill|auto-fill|parse", q):
            return None   # site's resume parser would overwrite fields we fill
        if re.search(r"cover", q):
            return Answer("FILE:cover", "profile") if ctx.get("cover_pdf") else None
        if re.search(r"resume|cv\b|curriculum|attach", q):
            return Answer("FILE:resume", "profile")
        return None

    if _EEO.search(q):
        return Answer("__DECLINE__", "eeo", sensitive=True)

    # JobPilot finds jobs itself, so nobody referred you (a real referral is applied for by hand).
    if re.search(r"\b(were|was|are) you referred\b|\breferred by (a|an) (current )?(employee|team member)|"
                 r"\breferral\b.*\b(name|employee)", q) and not re.search(r"how did you hear|source", q):
        return Answer("No", "rule")
    if c.answers.accept_agreements and _AGREEMENT.search(q):
        if ftype in ("text", "textarea", "") and re.search(r"sign|signature|full name|type your name|initials", q):
            return Answer(ctx["full"], "agreement", True)
        return Answer("__AGREE__", "agreement", True)

    # Authorization questions first: they often mention "current position/employer".
    if re.search(r"(legally )?(authori[sz]ed|eligible|legal right|right) to work", q):
        return Answer(_yn(wa.authorized_us), "profile", True) if wa.authorized_us is not None else None
    if re.search(r"(work|employment) authori[sz]ation (status|type)|(visa|immigration|citizenship) status|"
                 r"(current|your) (work )?visa( type)?$", q) \
            and not re.search(r"sponsor", q) and not re.match(r"(are|do|did|have|has|will|would|can|is)\b", q):
        return Answer(wa.status, "profile", True) if wa.status else None
    if re.search(r"sponsor|visa|h-?1b", q):
        return Answer(_yn(wa.needs_sponsorship), "profile", True) if wa.needs_sponsorship is not None else None
    if re.search(r"located in the (us|u\.s\.|united states)", q) and ctx.get("country") == "United States":
        return Answer("Yes", "rule")

    if re.search(r"preferred (first )?name|name you.?d prefer|prefer(red)? to be called", q):
        return Answer(ctx["first"], "profile")

    # Education + facts that follow from the resume itself.
    edu = ctx.get("edu") or {}
    resume_low = (ctx.get("resume_text") or "").lower()
    if re.fullmatch(r"(school|university|college|institution|school name|university name)( attended)?", q) and edu.get("school"):
        return Answer(edu["school"], "resume")
    if re.fullmatch(r"(highest )?(degree|degree type|level of education|education level)( obtained| earned)?", q) and edu.get("degree"):
        return Answer(edu["degree"], "resume")
    if re.fullmatch(r"(?:(?:discipline|major|field of study|area of study|concentration)(?: or | and | ?/ ?| )?)+", q) and edu.get("major"):
        return Answer(edu["major"], "resume")
    _g = r"(?:(?:anticipated|expected) )?(?:graduation|grad) (year|date)|(year|date) of graduation|(?:anticipated|expected) graduation"
    gm = re.fullmatch(rf"(?:{_g})(?:(?: or | ?/ ?)(?:{_g}))?", q)
    if gm and edu.get("year"):
        wants_date = "date" in q and "year" not in q
        return Answer(edu["date"] if wants_date and edu.get("date") else edu["year"], "resume")
    lv = edu.get("levels") or set()
    if re.search(r"gpa \((graduate|masters?)\)", q) and lv and "master" not in lv:
        return Answer("__NA__", "resume")
    if re.search(r"gpa \((doctorate|phd)\)", q) and lv and "doctorate" not in lv:
        return Answer("__NA__", "resume")
    if re.search(r"\b(sat|act|gre|gmat)\b( score)?", q) and not c.answers.report_test_scores:
        return Answer("__NA__", "profile")
    if re.search(r"gpa", q) and c.answers.gpa and not re.search(r"graduate\)|doctor|master|phd", q):
        return Answer(c.answers.gpa, "profile")
    if re.search(r"(security )?clearance", q) and not re.search(r"clearance|top secret|\bts/sci\b", resume_low) \
            and not re.match(r"(are|do|will|would|can)\b", q):
        return Answer("__NONE__", "resume")
    if re.search(r"employment history|employed by .{0,40} before|been employed (by|at|with)|worked (at|for) .{0,40} before", q) \
            and ctx.get("company"):
        worked = ctx["company"].lower() in resume_low
        return Answer("Yes" if worked else ("__NONE__" if "history" in q else "No"), "resume")
    if re.search(r"\bi-?9\b|employment eligibility verification", q) and c.work_authorization.authorized_us:
        return Answer("Yes", "profile")

    # Standard answers (profile.candidate.answers) — the questions nearly every form asks.
    sa = c.answers
    if re.search(r"(previously|ever|currently) (been )?(work|employ|consult)\w* (at|for|with|by)|"
                 r"(former|current|previous) (employee|contractor) (of|at)", q) and ctx.get("company"):
        # Deterministic: "No" unless this company appears in your resume.
        worked = ctx["company"].lower() in (ctx.get("resume_text") or "").lower()
        return Answer("Yes" if worked else "No", "resume")
    if re.search(r"how did you (first )?(hear|learn|find)|where did you (first )?(hear|find|learn)|source of (your )?application|referr(al|ed) source", q):
        return Answer(sa.how_heard, "profile") if sa.how_heard else None
    if re.search(r"(at least|over|older than) (the age of )?18|18 years (of age )?or older|legal (working )?age", q):
        return Answer(_yn(sa.over_18), "profile") if sa.over_18 is not None else None
    if re.search(r"salary|compensation|pay (expectation|requirement|range)|desired (pay|rate|base)|expected (pay|base)", q) \
            and ftype in ("text", "textarea", "", "number"):
        val = ctx.get("salary_ask") or sa.salary_expectation
        if val and ftype == "number":
            val = re.sub(r"[^\d]", "", val.split("-")[0])     # number boxes take digits only
        return Answer(val, "profile") if val else None
    if re.search(r"(earliest|when can you|available to) start|start date|notice period|availability to start", q) \
            and ftype in ("text", "textarea", "", "date"):
        return Answer(sa.earliest_start, "profile") if sa.earliest_start else None
    if re.search(r"\b(address|where|city|location)\b.*\b(plan|intend|will|would)\b.*\bwork", q) \
            and ftype in ("text", "textarea", "") and not re.search(r"payroll|tax|street|zip|postal", q):
        loc = c.location or ""
        if not loc:
            return None
        return Answer(f"{loc} (open to relocating)" if sa.willing_to_relocate else loc, "profile")
    if re.search(r"(currently )?(based|located|living|reside) in the (us|u\.s\.|united states)\b", q) and is_us_location(c.location):
        return Answer("Yes", "profile")
    if re.search(r"salary expectations? (align|fit|fall) (with|within)|comfortable with the (posted |listed )?(salary|pay|compensation) range", q) \
            and ctx.get("posted_range"):
        return Answer("Yes", "profile")    # JobPilot always asks $5k under the posted max: inside the range by design
    if re.search(r"(willing|consent|agree)\b.{0,40}\bbackground (check|screen|investigation)|background (check|screen)\b.{0,40}\b(willing|consent|agree)", q):
        return Answer("Yes", "profile")    # you said Yes for every company (2026-12-21)
    if re.search(r"relocat", q):
        return Answer(_yn(sa.willing_to_relocate), "profile") if sa.willing_to_relocate is not None else None
    if re.search(r"(work|come|commute) (in|into|to|from) (the|our|an) office|on-?site|in[- ]office|in[- ]person|hybrid (schedule|work|policy)|"
                 r"days (a|per) week in|(work|working) (model|arrangement|setup)|location and working|"
                 r"work (from|at|in) (our|the) [\w .,-]{0,40}office|days (a|per) month (in|at|from)", q):
        return Answer(_yn(sa.onsite_ok), "profile") if sa.onsite_ok is not None else None
    if re.search(r"links? (to|of) (any )?(open[- ]source|projects|your work|work samples)|github (profile|url|link)|portfolio", q):
        v = sa.open_source_links or c.github or c.website
        return Answer(v, "profile") if v else None
    if re.search(r"(total |how many )years( of)? (professional |relevant |work )?experience(?! (with|in|using))", q) \
            and not re.search(r"experience\b.*\b(with|in|using|on|of)\b", q) \
            and c.years_experience is not None and ftype in ("text", ""):
        return Answer(str(int(c.years_experience)) if c.years_experience == int(c.years_experience)
                      else str(c.years_experience), "profile")

    # Personal-detail fields are short labels. A long sentence or a yes/no question that merely
    # mentions "employer" or "location" is a real question — never answer it from the profile.
    if len(q.split()) > 8 or re.match(r"(are|do|did|have|has|will|would|can|is|were)\b", q):
        return None

    table: list[tuple[str, str | None]] = [
        (r"^(legal )?first name|given name|^first$", ctx["first"]),
        (r"^(legal )?last name|surname|family name|^last$", ctx["last"]),
        (r"preferred (first )?name|name you.?d prefer|nickname", ctx["first"]),
        (r"^(full |legal |your )?name$|^full name|^legal name|^full legal name", ctx["full"]),
        (r"e-?mail", c.email),
        (r"phone|mobile|cell", c.phone or None),
        (r"linked ?in", c.linkedin or None),
        (r"github", c.github or None),
        (r"portfolio|personal (web)?site|^website|other website", c.website or c.github or None),
        (r"most recent (company|employer)|(last|previous) (company|employer)", ctx.get("recent_company")),
        (r"current (company|employer)|^company$|^employer$", ctx.get("current_company")),
        (r"current location|^location|where are you (currently )?(located|based)|^city", c.location or None),
    ]
    for pat, val in table:
        if re.search(pat, q):
            return Answer(val, "profile") if val else None

    if re.search(r"^country\b|(country|place) of residence|which country|country (do )?you (currently )?(live|reside)", q) and ctx.get("country"):
        return Answer(ctx["country"], "rule")
    if re.search(r"cover letter", q) and ftype in ("textarea", "text") and ctx.get("cover_text"):
        return Answer(ctx["cover_text"], "profile")
    return None


def status_choice(options: list[str], status: str) -> str | None:
    """Map a work-authorization status (e.g. "F-1 OPT") onto forms that ask by employer scope.
    OPT / STEM OPT / EAD / green card / citizen = can work for any employer; H-1B = current employer only."""
    s = (status or "").lower()
    if re.search(r"\bopt\b|\bead\b|citizen|green card|permanent resident|asylee|refugee", s):
        want = r"any (u\.?s\.? )?employer|without (any )?restriction|unrestricted"
    elif re.search(r"h-?1b|tn\b|o-?1|l-?1", s):
        want = r"current employer|employer.specific|requires? (a )?transfer"
    else:
        return None
    hits = [o for o in options if re.search(want, o or "", re.I)]
    return hits[0] if len(hits) == 1 else None


def pick_option(options: list[str], value: str) -> str | None:
    """Choose the option text that matches an answer. Exact → startswith → contains; yes/no aware."""
    if not options:
        return None
    opts = [o for o in options if o and not re.fullmatch(r"(select|choose|please select)\s*\.*", o.strip(), re.I)]
    if value == "__DECLINE__":
        return next((o for o in opts if _DECLINE.search(o)), None)
    if value == "__AGREE__":
        agree = [o for o in opts if _AGREE_OPTION.search(o) and not re.search(r"\b(not|don.t|do not|decline|disagree)\b", o, re.I)]
        if len(agree) == 1:
            return agree[0]
        return opts[0] if len(opts) == 1 else None     # a lone consent checkbox: its label is the agreement
    if value in ("__NA__", "__NONE__"):
        rx = re.compile(r"^(n/?a|not applicable|none|no( (active )?clearance)?|i (do not|don.t) have|did not|have not)\b", re.I)
        return next((o for o in opts if rx.search(o.strip())), None)
    v = value.strip().lower()
    for o in opts:
        if o.strip().lower() == v:
            return o
    starts = re.compile(r"^" + re.escape(v) + r"(?![a-z0-9])")   # "No," ok — "Not sure" is not "No"
    started = [o for o in opts if starts.search(o.strip().lower())]
    if v in ("yes", "no"):
        # never map yes/no by substring ("Not sure" contains "no")
        return started[0] if len(started) == 1 else None
    contained = [o for o in opts if v in o.lower() or o.lower() in v]
    toks = re.findall(r"[a-z0-9]+(?:-[a-z0-9]+)?", v)
    tokened = [o for o in opts if len(toks) >= 2 and
               all(re.search(r"(?<![a-z0-9])" + re.escape(t) + r"(?![a-z0-9])", o.lower()) for t in toks)]
    # Every looser rule must point at the SAME single option; otherwise ask you, never guess
    # (e.g. "F-1 OPT" vs. "F-1 (OPT)" and "F-1 OPT STEM extension").
    cands = {o for o in started + contained + tokened}
    if len(cands) == 1:
        return cands.pop()
    return None


def is_us_location(loc: str) -> bool:
    return bool(re.search(r"united states|\busa?\b|, ?[A-Z]{2}\b", loc or ""))
