"""Application filler / submitter for Greenhouse, Lever and Ashby (PLAN R14–R17).

Modes
  shadow : fill every field + full-page screenshot, never press submit.
  live   : submit when ALL gates pass. The first `shadow_runs_per_ats` per ATS are still shadow
           runs so you can check the filler on real forms first.
Never: bypass a CAPTCHA, guess an answer, or retry a submission whose outcome is unclear
(that could apply twice). Those cases go to "Needs you" with a screenshot.
"""
from __future__ import annotations

import json
import re
import time
from datetime import datetime
from importlib import resources
from pathlib import Path
from typing import Callable

from .. import paths
from ..db import DB, now
from ..jd import fetch_one
from ..tailor import job_dir
from .answers import Answer, clean_question, pick_option, question_key, rule_answer

FIELDS_JS = resources.files("jobpilot.apply").joinpath("fields.js").read_text(encoding="utf-8")

_POSTING = {
    "greenhouse": re.compile(r"^https://(job-boards|boards)(\.eu)?\.greenhouse\.io/[^/]+/jobs/\d+"),
    "lever": re.compile(r"^https://jobs(\.eu)?\.lever\.co/[^/]+/[0-9a-f-]{36}"),
    "ashby": re.compile(r"^https://jobs\.ashbyhq\.com/[^/]+/[0-9a-f-]{36}"),
}
_CONFIRM = re.compile(r"thank(s| you) for (applying|your (application|interest))|application (has been |was )?"
                      r"(submitted|received)|we.?ve received your application|successfully (submitted|applied)", re.I)
_ERRORS = re.compile(r"(this field|field) is required|please (fill|complete|enter)|is invalid|"
                     r"there (was|were) (an )?errors?", re.I)


def posting_url(job) -> str | None:
    """The single-posting URL to apply on, or None if we only have a board/aggregator link."""
    for u in (job["apply_url"], job["url"]):
        u = (u or "").split("?")[0].split("#")[0].rstrip("/")
        for ats, rx in _POSTING.items():
            m = rx.match(u)
            if m:
                base = m.group(0)
                return {"greenhouse": base, "lever": base + "/apply", "ashby": base + "/application"}[ats]
    return None


_SHORTENERS = re.compile(r"^https?://(grnh\.se|lever\.to|bit\.ly|lnkd\.in|t\.co)/", re.I)
# Never auto-filled: their terms forbid bots, or they need an account per employer.
NEVER_HOSTS = re.compile(r"(linkedin|indeed|glassdoor|ziprecruiter|monster|dice|simplyhired|careerbuilder|"
                         r"myworkday(jobs|site)?|workday\.com|icims|taleo|successfactors|oraclecloud|brassring|"
                         r"ultipro|ukg|adp\.com|paylocity|paycom|ycombinator|google\.com|amazon\.jobs|apple\.com|"
                         r"ripplehire|infor\.com|phenompeople|avature|jobvite\.com/.*login|eightfold)", re.I)
EMBEDDED_ATS = re.compile(r"(boards|job-boards)(\.eu)?\.greenhouse\.io/embed/job_app|jobs(\.eu)?\.lever\.co/|jobs\.ashbyhq\.com/|"
                          r"apply\.workable\.com|\.recruitee\.com|\.bamboohr\.com/careers|\.breezy\.hr|\.jobvite\.com|"
                          r"\.applytojob\.com|\.teamtailor\.com|jobs\.smartrecruiters\.com", re.I)


def generic_url(job) -> str | None:
    """A non-Greenhouse/Lever/Ashby page that might hold a simple application form."""
    for u in (job["apply_url"], job["url"]):
        u = (u or "").strip()
        if u.startswith("https://") and not NEVER_HOSTS.search(u.split("/")[2]) and not _SHORTENERS.match(u):
            return u
    return None


def site_key(job) -> str:
    """Shadow runs are counted per ATS, and per website for generic forms."""
    if job["ats"] in ("greenhouse", "lever", "ashby") and posting_url(job):
        return job["ats"]
    u = generic_url(job) or ""
    host = u.split("/")[2] if u.count("/") >= 2 else ""
    return "site:" + ".".join(host.split(".")[-2:]) if host else "unknown"


def resolve_posting(db: DB, job) -> str | None:
    """posting_url(), but first follow known short links (grnh.se → Greenhouse) and remember the result."""
    u = posting_url(job)
    if u:
        return u
    src = job["apply_url"] or job["url"] or ""
    if not _SHORTENERS.match(src):
        return None
    import requests
    try:
        final = requests.get(src, timeout=20, allow_redirects=True,
                             headers={"User-Agent": "Mozilla/5.0 (Macintosh) JobPilot"}).url
    except requests.RequestException:
        return None
    from ..models import detect_ats
    row = dict(job)
    row["apply_url"] = final
    u = posting_url(row)
    if u:
        db.update_job(job["id"], apply_url=final, ats=detect_ats(final))
    return u


def _split_name(full: str) -> tuple[str, str]:
    parts = full.strip().split()
    return (parts[0], " ".join(parts[1:])) if len(parts) > 1 else (full.strip(), "")


_PAY_WORDS = re.compile(r"salary|compensation|pay range|base pay|pay rate|wage|\bOTE\b|annual pay", re.I)


def posted_salary_range(job) -> tuple[float | None, float | None]:
    """The job's own posted pay range: salary fields first, else the text around pay words in the description."""
    lo, hi = job["salary_min"], job["salary_max"]
    if lo and hi:
        return float(lo), float(hi)
    from ..sources._http import parse_salary
    desc = job["description"] or ""
    for m in _PAY_WORDS.finditer(desc):
        lo, hi = parse_salary(desc[max(0, m.start() - 60): m.end() + 160])
        if lo and hi and hi > lo:
            return lo, hi
    return None, None


def salary_ask(job, profile) -> str:
    """Posted range → $5,000 below its top (never below its bottom). No range → your own expectation."""
    lo, hi = posted_salary_range(job)
    if lo and hi:
        return f"${max(lo, hi - 5000):,.0f}"
    return profile.candidate.answers.salary_expectation


def _recent_company(resume: str) -> str | None:
    m = re.search(r"^###\s+.+?[—–-]\s+(.+?)(\s*\(|$)", resume, re.M)
    return m.group(1).strip() if m else None


def _current_company(resume: str) -> str | None:
    """Only a job you still hold: its date line must say Present/Current/Now (an ended job is not 'current')."""
    m = re.search(r"^###\s+.+?[—–-]\s+(.+?)(\s*\(|$)\s*\n+\s*(.+)", resume, re.M)
    if not m:
        return None
    return m.group(1).strip() if re.search(r"present|current|now", m.group(3), re.I) else None


def _docs(db: DB, job_id: str) -> dict[str, str]:
    return {r["kind"]: r["path"] for r in db.conn.execute("SELECT kind, path FROM documents WHERE job_id=?", (job_id,))}


def company_key(key: str, company: str) -> str:
    """Answer-bank key for one company only (e.g. "Why Anthropic?" must not be reused at Google)."""
    return f"{key}@{(company or '').strip().lower()}"


def _bank(db: DB, key: str, company: str = "") -> str | None:
    """A company-specific answer wins over the general one; "{company}" in an answer becomes the name."""
    for k in ([company_key(key, company)] if company else []) + [key]:
        r = db.conn.execute("SELECT answer FROM answers WHERE question_key=? AND answer IS NOT NULL", (k,)).fetchone()
        if r:
            return r[0].replace("{company}", company) if company else r[0]
    return None


def is_paused() -> bool:
    return (paths.data_home() / "PAUSED").exists()


# ------------------------------------------------------------------ planning

def plan(fields: list[dict], job, profile, db: DB, ctx: dict) -> tuple[list[dict], list[dict]]:
    """Turn discovered fields into fill actions. Returns (actions, missing_required)."""
    actions, missing = [], []
    groups: dict[str, list[dict]] = {}
    for f in fields:
        if f["type"] in ("radio", "checkbox"):
            groups.setdefault(f["question"] or f["name"] or f["jp"], []).append(f)
    seen_groups = set()
    for f in fields:
        is_group = f["type"] in ("radio", "checkbox")
        q = f["question"]
        if is_group:
            gk = q or f["name"] or f["jp"]
            if gk in seen_groups:
                continue
            seen_groups.add(gk)
            members = groups[gk]
            required = any(m["required"] for m in members)
            options = [m["option"] for m in members]
        else:
            members, required, options = [f], f["required"], f["options"]
        if f["value"] and f["type"] not in ("file",) and not is_group:
            continue   # already filled (e.g. by the site's own resume autofill)

        if f["type"] == "file" and not re.search(r"resume|cv\b|curriculum|cover|attach|photo|avatar|image", q or "", re.I):
            # Unreadable label (e.g. Workable's "SVGs not supported…"): the only upload that takes documents
            # is the resume; image-only uploads (profile photo) are left alone.
            doc_uploads = [x for x in fields if x["type"] == "file" and re.search(r"pdf|\.docx?|msword", x["accept"] or "", re.I)
                           and not re.search(r"cover", x["question"] or "", re.I)]
            if len(doc_uploads) == 1 and doc_uploads[0] is f:
                q = "Resume"
        if not required and re.search(r"\blocation\b|\baddress\b|\bcity\b|where (are )?you (currently )?(located|based|live)|"
                                      r"\bzip\b|postal|county|\bstate\b", q or "", re.I):
            continue    # you asked: don't give your location unless the form requires it
        ans: Answer | None = rule_answer(q, f["type"], profile, ctx)
        if ans is None and ctx.get("country") and any((o or "").strip().lower().startswith(("united states", "usa", "us "))
                                                      for o in options) \
                and re.search(r"locat|countr|reside|based|live", q, re.I):
            ans = Answer(next(o for o in options if (o or "").strip().lower().startswith(("united states", "usa", "us "))), "rule")
        if ans is None and options and re.search(r"\bwhat (u\.?s\.? )?state\b|\bstate (do you|are you) (live|reside|located)|"
                                                  r"\bstate of residence\b", q, re.I):
            st = expand_state(profile.candidate.location).split(",")[-1].strip()
            hit = [o for o in options if (o or "").strip().lower() == st.lower()]
            if len(hit) == 1:
                ans = Answer(hit[0], "profile")
        if ans is None:
            banked = _bank(db, question_key(q, job["company"]), job["company"])
            if banked is not None:
                ans = Answer(banked, "bank")
        if ans is None:
            if required:
                from .ai_answers import is_ai_question
                cq = clean_question(q) or f["name"]
                missing.append({"question": cq, "key": question_key(q, job["company"]), "options": options,
                                "field": f, "ai_ok": is_ai_question(cq, f["type"] if f["tag"] != "textarea" else "textarea", options)})
            continue
        if ans.value == "__DECLINE__" and not options and f["role"] != "combobox":
            continue   # free-text demographic box with no "decline" choice: leave it blank
        if options and ans.source == "profile" and ans.value == profile.candidate.work_authorization.status \
                and pick_option(options, ans.value) is None:
            from .answers import status_choice
            mapped = status_choice(options, ans.value)
            if mapped:
                ans = Answer(mapped, ans.source, ans.sensitive)
        if ans.value == "__AGREE__" and not options and f["role"] != "combobox":
            ans = Answer("I agree", ans.source)
        if ans.value in ("__NA__", "__NONE__") and not options and f["role"] != "combobox":
            ans = Answer("N/A" if ans.value == "__NA__" else "None", ans.source)
        actions.append({"field": f, "members": members, "options": options, "answer": ans,
                        "required": required, "question": clean_question(q)})
    return actions, missing


# ------------------------------------------------------------------ filling (Playwright)

_STATES = dict(AL="Alabama", AK="Alaska", AZ="Arizona", AR="Arkansas", CA="California", CO="Colorado", CT="Connecticut",
               DE="Delaware", DC="District of Columbia", FL="Florida", GA="Georgia", HI="Hawaii", ID="Idaho", IL="Illinois",
               IN="Indiana", IA="Iowa", KS="Kansas", KY="Kentucky", LA="Louisiana", ME="Maine", MD="Maryland",
               MA="Massachusetts", MI="Michigan", MN="Minnesota", MS="Mississippi", MO="Missouri", MT="Montana",
               NE="Nebraska", NV="Nevada", NH="New Hampshire", NJ="New Jersey", NM="New Mexico", NY="New York",
               NC="North Carolina", ND="North Dakota", OH="Ohio", OK="Oklahoma", OR="Oregon", PA="Pennsylvania",
               RI="Rhode Island", SC="South Carolina", SD="South Dakota", TN="Tennessee", TX="Texas", UT="Utah",
               VT="Vermont", VA="Virginia", WA="Washington", WV="West Virginia", WI="Wisconsin", WY="Wyoming")


def expand_state(val: str) -> str:
    """'Manchester, NH' → 'Manchester, New Hampshire' (location dropdowns spell states out)."""
    m = re.fullmatch(r"\s*(.+?),\s*([A-Za-z]{2})\s*", val or "")
    return f"{m.group(1)}, {_STATES[m.group(2).upper()]}" if m and m.group(2).upper() in _STATES else val


_MONTHS = {m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}


def _month_year(v: str) -> tuple[int, int] | None:
    v = v.strip().lower()
    m = re.fullmatch(r"([a-z]{3})[a-z]*\.?\s+(\d{4})", v)
    if m and m.group(1) in _MONTHS:
        return _MONTHS[m.group(1)], int(m.group(2))
    m = re.fullmatch(r"(\d{1,2})/(?:\d{1,2}/)?(\d{4})|(\d{4})-(\d{2})(?:-\d{2})?", v)
    if m:
        return (int(m.group(1)), int(m.group(2))) if m.group(1) else (int(m.group(4)), int(m.group(3)))
    return None


def same_value(want: str, got: str) -> bool:
    """Did the field keep our value? Allows a date widget re-formatting 'May 2026' as '05/01/2026'."""
    w, g = (want or "").strip(), (got or "").strip()
    if w.lower() == g.lower():
        return True
    # Phone widgets re-format ("+1 555 010 1234" → "(555) 010-1234", country code in a flag picker).
    if re.fullmatch(r"[+\d\s().-]{10,}", w):
        dw, dg = re.sub(r"\D", "", w), re.sub(r"\D", "", g)
        if len(dg) >= 10 and dw[-10:] == dg[-10:]:
            return True
    mw = _month_year(w)
    return bool(g) and mw is not None and mw == _month_year(g)


def _loc(page, f):
    return page.locator(f'[data-jp="{f["jp"]}"]')


def _fill_one(page, act: dict, ctx: dict) -> str | None:
    """Fill one action. Returns an error string, or None on success."""
    f, ans = act["field"], act["answer"]
    val = ans.value
    try:
        if f["type"] == "file":
            path = ctx["resume_pdf"] if val == "FILE:resume" else ctx.get("cover_pdf")
            if not path:
                return "no file to upload"
            _loc(page, f).set_input_files(path)
            return None
        if f["type"] == "checkbox" and "||" in val:
            # "Select all that apply": every listed option, each matched exactly — or nothing is ticked.
            want = [v.strip() for v in val.split("||") if v.strip()]
            picks = [pick_option(act["options"], v) for v in want]
            if None in picks:
                return f"no option matches '{want[picks.index(None)]}'"
            for choice in picks:
                m = next(m for m in act["members"] if m["option"] == choice)
                _loc(page, m).check(force=True)
            return None
        if f["type"] in ("radio", "checkbox"):
            choice = pick_option(act["options"], val)
            if not choice:
                return f"no option matches '{val}'"
            m = next(m for m in act["members"] if m["option"] == choice)
            if m["tag"] == "button":          # toggle-button groups (Ashby Yes/No)
                _loc(page, m).click()
                page.wait_for_timeout(150)
                return None if _loc(page, m).get_attribute("aria-pressed") == "true" else "button did not stay selected"
            if m["tag"] == "aria":            # div role=radio groups (Workable YES/NO)
                dismiss_cookies(page)               # Workable's banner appears after the form loads
                lab = _loc(page, m).locator("label")
                _click(lab.first if lab.count() else _loc(page, m))
                page.wait_for_timeout(150)
                return None if _loc(page, m).get_attribute("aria-checked") == "true" else "option did not stay selected"
            _loc(page, m).check(force=True)
            return None
        if f["tag"] == "select":
            choice = pick_option(act["options"], val)
            if not choice:
                return f"no option matches '{val}'"
            _loc(page, f).select_option(label=choice)
            return None
        if f["role"] == "combobox":
            box = _loc(page, f)
            box.click()
            page.wait_for_timeout(300)
            opts = page.locator('[role="option"]:visible')
            texts = [t.strip() for t in opts.all_inner_texts()]
            if val != "__DECLINE__" and not pick_option(texts, val):
                box.fill(val)
                page.wait_for_timeout(500)
                texts = [t.strip() for t in opts.all_inner_texts()]
            choice = pick_option(texts, val) or pick_option(texts, expand_state(val))
            if not choice:
                box.press("Escape")
                return f"no dropdown option matches '{val}'"
            opts.nth(texts.index(choice)).click()
            return None
        box = _loc(page, f)
        box.fill(val)
        box.press("Tab")       # commits + closes date pickers (react-datepicker parses "May 2026" → 05/01/2026)
        page.wait_for_timeout(200)
        if same_value(val, box.input_value()):
            return None
        # Autocomplete inputs (e.g. Lever "Current location") wipe free text unless a suggestion is picked.
        box.fill("")
        box.press_sequentially(val[:40], delay=40)
        page.wait_for_timeout(1500)
        key = val.split(",")[0].strip().lower()
        sugg = page.locator('[role="option"]:visible, .dropdown-results div:visible, .pac-item:visible, '
                            'li[class*="suggest" i]:visible, div[class*="suggest" i]:visible')
        for i in range(min(sugg.count(), 10)):
            t = sugg.nth(i).inner_text().strip()
            if t and key in t.lower():
                sugg.nth(i).click()
                page.wait_for_timeout(300)
                return None if box.input_value().strip() else "value cleared after picking suggestion"
        return f"field did not keep the value (autocomplete with no matching suggestion for '{val[:30]}')"
    except Exception as e:  # noqa: BLE001
        return f"{type(e).__name__}: {str(e).splitlines()[0][:120]}"


def challenge_visible(page) -> bool:
    """A CAPTCHA puzzle the user must solve is on screen (invisible badges don't count)."""
    for fr in page.locator("iframe").all():
        src = (fr.get_attribute("src") or "")
        if re.search(r"recaptcha.*/bframe|hcaptcha|challenges\.cloudflare", src):   # size check below skips checkbox badges
            box = fr.bounding_box()
            visible = fr.is_visible() and fr.evaluate(
                "e => { for (let n = e; n; n = n.parentElement) { const s = getComputedStyle(n);"
                " if (s.visibility === 'hidden' || s.display === 'none' || +s.opacity === 0) return false; }"
                " return true; }")
            if visible and box and box["width"] > 100 and box["height"] > 100:
                return True
    return False


_CODE_PROMPT = re.compile(r"(verification|security|confirmation) code (was|has been) sent|enter the \d+-character code|"
                          r"enter (the|your) (verification|security) code", re.I)
CODE_WAIT_MINUTES = 15


def code_prompt_visible(page) -> bool:
    """The site emailed a one-time code that must be typed before it accepts the application (Greenhouse)."""
    try:
        return bool(_CODE_PROMPT.search(page.locator("body").inner_text(timeout=5000)))
    except Exception:  # noqa: BLE001
        return False


def code_file() -> Path:
    return paths.data_home() / "verification_code.txt"


def wait_for_code(log, minutes: int = CODE_WAIT_MINUTES) -> str | None:
    """Wait for you (or Claude, on your word) to put the emailed code in ~/jobpilot-data/verification_code.txt."""
    f = code_file()
    f.unlink(missing_ok=True)                      # never reuse an old code
    log(f"    📧 the site emailed you a verification code. Put it in {f} "
        f"(or tell Claude) — waiting up to {minutes} min…")
    deadline = datetime.now().timestamp() + minutes * 60
    while datetime.now().timestamp() < deadline:
        if f.exists():
            code = re.sub(r"\s", "", f.read_text(encoding="utf-8"))
            f.unlink(missing_ok=True)
            if code:
                return code
        time.sleep(2)
    return None


def enter_code(page, code: str) -> None:
    """Type the code into the one-character boxes (they auto-advance) or a single code field."""
    boxes = page.locator('input[maxlength="1"]:visible')
    if boxes.count() >= len(code):
        for i, ch in enumerate(code):
            boxes.nth(i).fill(ch)
    else:
        box = page.locator('input[autocomplete="one-time-code"]:visible, input[name*="code" i]:visible, '
                           'input[id*="code" i]:visible').first
        box.fill(code)
    page.wait_for_timeout(300)


_SUBMIT_TEXT = re.compile(r"^\s*(submit( (my |your )?application)?|apply( now)?|send application)\s*$", re.I)


def _submit_button(page):
    for sel in ('button[type="submit"]:visible', 'input[type="submit"]:visible',
                '.ashby-application-form-submit-button:visible'):
        loc = page.locator(sel)
        if loc.count():
            return loc.first
    loc = page.locator("button:visible").filter(has_text=_SUBMIT_TEXT)   # e.g. Ashby: no type=submit
    return loc.first if loc.count() else None


_COOKIE_BOX = ('[data-ui="cookie-consent"], [aria-label*="cookie" i], [id*="cookie" i], [class*="cookie" i], '
               '#onetrust-banner-sdk, #CybotCookiebotDialog, [id*="consent" i]')
_COOKIE_BTN = re.compile(r"^\s*(decline( all)?|reject( all)?( cookies)?|only (necessary|essential)( cookies)?|"
                         r"necessary only|essential only|accept( all)?( cookies)?|i agree|agree|got it|ok)\s*$", re.I)


def dismiss_cookies(page) -> bool:
    """Close a cookie banner that covers the form. Prefers Decline / essential-only; accepts only if that's the sole option."""
    try:
        boxes = page.locator(_COOKIE_BOX).filter(has=page.locator("button:visible"))
        if not boxes.count():
            return False
        btns = boxes.first.locator("button:visible").filter(has_text=_COOKIE_BTN)
        if not btns.count():
            return False
        texts = [t.strip().lower() for t in btns.all_inner_texts()]
        pick = next((i for i, t in enumerate(texts) if re.match(r"(decline|reject|only|necessary|essential)", t)), 0)
        btns.nth(pick).click(timeout=5000)
        page.wait_for_timeout(500)
        return True
    except Exception:  # noqa: BLE001 — a banner we can't close is handled by the DOM-click fallback
        return False


def _click(el) -> None:
    """Click; if a cookie banner or sticky footer covers the button, fall back to a direct DOM click."""
    try:
        dismiss_cookies(el.page)
        el.scroll_into_view_if_needed(timeout=5000)
        el.click(timeout=10000)
    except Exception:  # noqa: BLE001
        el.evaluate("e => e.click()")


def _wait_outcome(page, wait_ms: int) -> str:
    """'submitted' | 'challenge' | 'errors' | 'uncertain'"""
    deadline = datetime.now().timestamp() + wait_ms / 1000
    while datetime.now().timestamp() < deadline:
        body = page.locator("body").inner_text(timeout=5000)
        if _CONFIRM.search(body) or re.search(r"thank|confirmation|success", page.url, re.I):
            return "submitted"
        page.wait_for_timeout(1000)
    if challenge_visible(page):
        return "challenge"
    if _ERRORS.search(page.locator("body").inner_text(timeout=5000)):
        return "errors"
    return "uncertain"


# ------------------------------------------------------------------ finding the form

def _settle(page) -> None:
    try:
        page.wait_for_load_state("networkidle", timeout=12000)
    except Exception:  # noqa: BLE001 — some sites keep a socket open
        pass


def unfilled_required(fields: list[dict]) -> list[str]:
    """Questions that are required but still empty after filling (PLAN: never call a half-filled form ready)."""
    out, groups = [], {}
    for f in fields:
        if f["type"] in ("radio", "checkbox"):
            groups.setdefault(f["question"] or f["name"] or f["jp"], []).append(f)
        elif f["required"] and not f["value"]:
            out.append(clean_question(f["question"]) or f["name"] or f["jp"])
    for q, members in groups.items():
        if any(m["required"] for m in members) and not any(m["value"] for m in members):
            out.append(clean_question(q) or q)
    return out


def _scan(target) -> list[dict]:
    try:
        return target.evaluate(FIELDS_JS)
    except Exception:  # noqa: BLE001 — cross-origin or detached frame
        return []


def _is_form(fields: list[dict]) -> bool:
    types = {f["type"] for f in fields}
    qs = " ".join(f["question"].lower() for f in fields)
    return "file" in types or ("email" in types or "e-mail" in qs or "email" in qs) and len(fields) >= 3


def find_form(page, log=lambda m: None):
    """Return (target, fields, why_not). target is the page or a frame holding the application form."""
    dismiss_cookies(page)
    for attempt in (1, 2):
        fields = _scan(page)
        for _ in range(12):       # JS-rendered forms (Ashby) can take several seconds to appear
            if _is_form(fields):
                return page, fields, ""
            page.wait_for_timeout(1000)
            fields = _scan(page)
        for fr in page.frames[1:]:
            if EMBEDDED_ATS.search(fr.url or ""):
                log(f"    form is embedded from {fr.url.split('/')[2]} — opening it directly")
                page.goto(fr.url, wait_until="domcontentloaded", timeout=45000)
                _settle(page)
                fields = _scan(page)
                if _is_form(fields):
                    return page, fields, ""
                break
        best = None
        for fr in page.frames[1:]:
            ff = _scan(fr)
            if _is_form(ff) and (best is None or len(ff) > len(best[1])):
                best = (fr, ff)
        if best:
            return best[0], best[1], ""
        if attempt == 2:
            break
        btn = page.locator('a:visible, button:visible').filter(
            has_text=re.compile(r"^\s*(apply( now| for this (job|position|role)| here| online)?|i.?m interested|submit (your )?application)\s*$", re.I))
        if not btn.count():
            break
        el = btn.first
        href = el.get_attribute("href") if el.evaluate("e => e.tagName") == "A" else None
        if href and not href.startswith(("#", "javascript:", "mailto:")):
            from urllib.parse import urljoin
            target_url = urljoin(page.url, href)
            if NEVER_HOSTS.search(target_url.split("/")[2] if "//" in target_url else ""):
                return page, [], f"the Apply button leads to {target_url.split('/')[2]}, which needs an account"
            page.goto(target_url, wait_until="domcontentloaded", timeout=45000)
        else:
            el.click()
        _settle(page)
        page.wait_for_timeout(800)
    return page, [], _why_no_form(page)


def _why_no_form(page) -> str:
    """Say WHY there is no form: a known account portal, a sign-in wall, or truly nothing found."""
    try:
        host = (page.url or "").split("/")[2]
    except IndexError:
        host = ""
    if NEVER_HOSTS.search(page.url or ""):
        return f"this job is on {host}, which needs an account — apply yourself with the tailored resume"
    try:
        body = page.locator("body").inner_text(timeout=3000)[:20000]
    except Exception:  # noqa: BLE001
        body = ""
    if re.search(r"\b(sign in|log ?in|create (an |your )?account|register to apply)\b", body, re.I) \
            and not re.search(r"\b(first name|resume|cv)\b", body, re.I):
        return f"{host} asks you to sign in or create an account — apply yourself with the tailored resume"
    return f"no application form found on {host or 'the page'}"


def _login_wall(target) -> bool:
    try:
        return target.locator('input[type="password"]:visible').count() > 0
    except Exception:  # noqa: BLE001
        return False


# ------------------------------------------------------------------ one job

def apply_one(db: DB, job, profile, browser, live: bool, headed: bool, log: Callable[[str], None]) -> str:
    url = posting_url(job) or generic_url(job)
    docs = _docs(db, job["id"])
    resume = profile.candidate.resume_path().read_text(encoding="utf-8", errors="replace")
    first, last = _split_name(profile.candidate.name)
    ctx = {"first": first, "last": last, "full": profile.candidate.name,
           "resume_pdf": docs.get("resume_pdf"), "cover_pdf": docs.get("cover_pdf"),
           "cover_text": Path(docs["cover_md"]).read_text() if docs.get("cover_md") else None,
           "salary_ask": salary_ask(job, profile), "posted_range": bool(posted_salary_range(job)[1]), "current_company": _current_company(resume), "recent_company": _recent_company(resume), "resume_text": resume,
           "company": __import__("jobpilot.models", fromlist=["normalize_company"]).normalize_company(job["company"]),
           "edu": __import__("jobpilot.apply.answers", fromlist=["education"]).education(resume),
           "country": "United States" if profile.search.country.upper() in ("USA", "US", "UNITED STATES") else None}
    out = job_dir(job)
    out.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")

    def record(mode, result, detail, shot="", fields=None, status=None):
        db.conn.execute("INSERT INTO applications(job_id,mode,result,detail,screenshot,fields,created_at) VALUES(?,?,?,?,?,?,?)",
                        (job["id"], mode, result, detail if isinstance(detail, str) else json.dumps(detail),
                         str(shot) if shot else "", json.dumps(fields or {}), now()))
        if status:
            db.update_job(job["id"], status=status)
        return result

    page = browser.new_page(viewport={"width": 1280, "height": 1000})
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=45000)
        _settle(page)
        target, fields, why_not = find_form(page, log)
        if not fields:
            return record("live" if live else "shadow", "needs_you", {"reason": why_not}, status="needs_you")
        if _login_wall(target):
            return record("live" if live else "shadow", "needs_you",
                          {"reason": "this site needs an account — apply yourself with the tailored resume"},
                          status="needs_you")
        actions, missing = plan(fields, job, profile, db, ctx)
        ai_qs = [m for m in missing if m.get("ai_ok")] if profile.candidate.answers.ai_written_answers else []
        if ai_qs:
            from ..llm import get_backend
            from .ai_answers import write_answers
            got = write_answers([m["question"] for m in ai_qs], job, resume, profile, get_backend(profile.ai), db)
            for i, m in enumerate(ai_qs):
                if i in got:
                    actions.append({"field": m["field"], "members": [m["field"]], "options": [],
                                    "answer": Answer(got[i], "ai"), "required": True, "question": m["question"]})
                    missing.remove(m)
            if got:
                log(f"    AI wrote {len(got)} fact-checked answer(s) to open questions")
        for m in missing:
            f = m.get("field")
            if f and f["role"] == "combobox" and not m["options"]:
                try:
                    box = target.locator(f'[data-jp="{f["jp"]}"]')
                    box.click()
                    target.wait_for_timeout(300)
                    m["options"] = [t.strip() for t in target.locator('[role="option"]:visible').all_inner_texts()][:40]
                    box.press("Escape")
                except Exception:  # noqa: BLE001
                    pass
        if missing:
            for m in missing:
                opts = [o for o in m["options"] if o and not re.fullmatch(r"(select|choose|please select)\s*\.*", o, re.I)]
                db.conn.execute("INSERT OR IGNORE INTO answers(question_key,question,answer,first_job_id,updated_at,options) "
                                "VALUES(?,?,NULL,?,?,?)", (m["key"], m["question"], job["id"], now(), json.dumps(opts)))
            log(f"    needs your answer to {len(missing)} question(s): " + "; ".join(m["question"][:60] for m in missing[:3]))
            return record("live" if live else "shadow", "needs_you",
                          {"reason": "questions", "blocked_by": [m["key"] for m in missing]}, status="needs_you")
        errors, filled = [], {}
        for act in actions:
            err = _fill_one(target, act, ctx)
            if err:
                if act["required"]:
                    errors.append(f"{act['question'][:60]}: {err}")
                continue
            v = act["answer"].value
            filled[act["question"][:80]] = ("[file]" if v.startswith("FILE:") else "[declined]" if v == "__DECLINE__" else "[agreed]" if v == "__AGREE__"
                                            else ("[AI] " if act["answer"].source == "ai" else "") + v[:300])
        # Audit: re-read the form. Anything required that is still empty blocks the job, whatever we think we filled.
        for q in unfilled_required(_scan(target)):
            if not any(e.startswith(q[:60]) for e in errors):
                errors.append(f"{q[:60]}: still empty after filling")
        shot = out / f"form-{'live' if live else 'shadow'}-{stamp}.png"
        page.screenshot(path=str(shot), full_page=True)
        if errors:
            log(f"    could not fill {len(errors)} required field(s): {errors[0]}")
            return record("live" if live else "shadow", "needs_you", {"reason": "fill_failed", "errors": errors},
                          shot, filled, status="needs_you")
        if not live:
            log(f"    test-filled {len(filled)} fields (not submitted) → {shot.name}")
            return record("shadow", "shadowed", f"{len(filled)} fields filled, not submitted", shot, filled,
                          status="shadowed")

        # ---- live submit
        if (challenge_visible(page) or (target is not page and challenge_visible(target))) and not headed:
            return record("live", "needs_you", {"reason": "captcha"}, shot, filled, status="needs_you")
        btn = _submit_button(target)
        if not btn:
            return record("live", "needs_you", {"reason": "no submit button found"}, shot, filled, status="needs_you")
        from datetime import timezone as _tz
        submit_at = datetime.now(_tz.utc)
        _click(btn)
        outcome = _wait_outcome(page, 20000)
        if outcome in ("challenge", "uncertain") and headed and not code_prompt_visible(target):
            log("    🧩 if a CAPTCHA puzzle is showing, solve it in the browser window (waiting up to 3 minutes)…")
            outcome = _wait_outcome(page, 180000)
        if outcome != "submitted" and code_prompt_visible(target) and profile.email.enabled:
            # Fully automatic: read the code from your inbox (read-only) and type it in.
            from ..mail.account import Account, MailError
            from ..mail.codes import wait_for_emailed_code
            try:
                log("    📧 reading the emailed verification code from your inbox…")
                auto_code = wait_for_emailed_code(Account.from_profile(profile), submit_at, minutes=3)
            except MailError as e:
                log(f"    ⚠️  could not read your inbox: {e}")
                auto_code = None
            if auto_code:
                enter_code(target, auto_code)
                btn = _submit_button(target)
                if btn:
                    _click(btn)
                outcome = _wait_outcome(page, 25000)
        if outcome != "submitted" and code_prompt_visible(target):
            if not profile.auto_apply.wait_for_email_code:
                shot2 = out / f"form-needs-code-{stamp}.png"
                page.screenshot(path=str(shot2), full_page=True)
                log("    ✋ this site emails a verification code before it accepts applications — "
                    "left unsent; apply yourself with the tailored resume")
                return record("live", "needs_you", {"reason": "site asks for an emailed verification code — "
                                                              "nothing was sent; apply yourself"},
                              shot2, filled, status="needs_you")
            code = wait_for_code(log)
            if not code:
                shot2 = out / f"form-needs-code-{stamp}.png"
                page.screenshot(path=str(shot2), full_page=True)
                log("    ⏳ no code received in time — nothing was sent; run it again when you can check your email")
                return record("live", "needs_you", {"reason": "email verification code not entered in time"},
                              shot2, filled, status="needs_you")
            enter_code(target, code)
            btn = _submit_button(target)
            if btn:
                _click(btn)
            outcome = _wait_outcome(page, 25000)
        shot2 = out / f"form-submitted-{stamp}.png"
        page.screenshot(path=str(shot2), full_page=True)
        if outcome == "submitted":
            db.bump_usage("apply")
            log("    ✅ submitted")
            return record("live", "submitted", "confirmation page detected", shot2, filled, status="applied")
        # Unclear outcome: never retry automatically (could apply twice).
        log(f"    ⚠️  outcome: {outcome} — parked for you to check")
        return record("live", "needs_you", {"reason": outcome}, shot2, filled, status="needs_you")
    except Exception as e:  # noqa: BLE001
        log(f"    ⚠️  {type(e).__name__}: {str(e).splitlines()[0][:150]}")
        return record("live" if live else "shadow", "error", f"{type(e).__name__}: {str(e)[:300]}")
    finally:
        page.close()


# ------------------------------------------------------------------ batch

def _shadow_count(db: DB, key: str) -> int:
    rows = db.conn.execute("SELECT j.* FROM applications a JOIN jobs j ON j.id=a.job_id "
                           "WHERE a.mode='shadow' AND a.result='shadowed'").fetchall()
    return sum(1 for r in rows if site_key(r) == key)


def open_question_keys(db: DB) -> set[str]:
    """Questions currently blocking a parked job (older ones may since be answered by rules)."""
    keys: set[str] = set()
    for (detail,) in db.conn.execute(
            "SELECT a.detail FROM applications a JOIN jobs j ON j.id=a.job_id WHERE j.status='needs_you' AND "
            "a.id=(SELECT MAX(id) FROM applications WHERE job_id=a.job_id)"):
        try:
            d = json.loads(detail)
        except (json.JSONDecodeError, TypeError):
            continue
        if isinstance(d, dict) and d.get("reason") == "questions":
            keys.update(d.get("blocked_by") or [])
    return keys


def _unblocked(db: DB, job_id: str) -> bool:
    """A needs_you job is retried only if it was parked for questions that are now all answered."""
    r = db.conn.execute("SELECT detail FROM applications WHERE job_id=? ORDER BY id DESC LIMIT 1", (job_id,)).fetchone()
    try:
        d = json.loads(r[0]) if r else {}
    except (json.JSONDecodeError, TypeError):
        return False
    keys = d.get("blocked_by") if isinstance(d, dict) and d.get("reason") == "questions" else None
    j = db.conn.execute("SELECT company FROM jobs WHERE id=?", (job_id,)).fetchone()
    company = (j[0] if j else "") or ""
    return bool(keys) and all(_bank(db, k, company) is not None for k in keys)


def gate_reasons(db: DB, job, profile, explicit: bool = False) -> list[str]:
    aa = profile.auto_apply
    why = []
    if not posting_url(job) and resolve_posting(db, job):
        job = db.get_job(job["id"])          # short link resolved → real ATS + URL now stored
    if not aa.enabled:
        why.append("auto-apply is turned off")
    if is_paused():
        why.append("paused (jobpilot resume)")
    key = site_key(job)
    if key in ("greenhouse", "lever", "ashby"):
        if key not in aa.ats:
            why.append(f"{key} is turned off in auto_apply.ats")
    elif "other" not in aa.ats:
        why.append("generic sites are turned off (add 'other' to auto_apply.ats)")
    elif not generic_url(job):
        why.append("only an aggregator/login site link (LinkedIn, Indeed, Workday…) — apply yourself")
    if not explicit and (job["score"] or 0) < aa.min_score:
        why.append(f"score {job['score']} < {aa.min_score}")
    if "resume_pdf" not in _docs(db, job["id"]):
        why.append("no resume PDF")
    if job["status"] in ("applied", "interview", "offer", "rejected", "skipped", "closed"):
        why.append(f"already {job['status']}")
    return why


def apply_jobs(db: DB, profile, log: Callable[[str], None] = print, live: bool | None = None,
               job_ids: list[str] | None = None, headed: bool | None = None) -> dict:
    aa = profile.auto_apply
    want_live = (aa.mode == "live") if live is None else live
    if is_paused():
        log("  auto-apply: paused — run `jobpilot resume` to continue")
        return {"applied": 0, "skipped": "paused"}
    explicit = bool(job_ids)
    if explicit:
        rows = [r for j in job_ids for r in db.jobs("id LIKE ?", (j + "%",))]
    else:
        rows = db.jobs("status IN ('tailored','needs_you','shadowed') AND score >= ?", (aa.min_score,), order="score DESC")
        rows = [r for r in rows if r["status"] == "tailored" or (r["status"] == "needs_you" and _unblocked(db, r["id"]))
                or (r["status"] == "shadowed" and want_live and _shadow_count(db, site_key(r)) >= aa.shadow_runs_per_ats)]
    todo = []
    for r in rows:
        reasons = gate_reasons(db, r, profile, explicit)
        if reasons:
            if explicit:
                log(f"  ⛔ {r['company']} — {r['title'][:40]}: " + "; ".join(reasons))
            continue
        todo.append(db.get_job(r["id"]))
    if not todo:
        log("  auto-apply: nothing ready to apply")
        return {"applied": 0}

    from playwright.sync_api import sync_playwright
    stats = {"submitted": 0, "shadowed": 0, "needs_you": 0, "error": 0, "closed": 0}
    with sync_playwright() as p:
        show = (not aa.headless) if headed is None else headed
        browser = p.chromium.launch(headless=not show)
        try:
            for r in todo:
                if want_live and db.usage("apply") >= aa.daily_cap:
                    log(f"  auto-apply: daily cap of {aa.daily_cap} reached")
                    break
                live_now = want_live and (explicit or _shadow_count(db, site_key(r)) >= aa.shadow_runs_per_ats)
                log(f"  {'APPLY' if live_now else 'test-fill'}: {r['company']} — {r['title'][:50]} ({site_key(r)})")
                if live_now:   # last liveness check right before submitting (PLAN R3)
                    res = fetch_one(r["url"], profile.sources.careerops.resolved_path())
                    if res.status == "closed":
                        db.update_job(r["id"], status="closed", filter_reason="posting closed before applying")
                        stats["closed"] += 1
                        log("    posting is closed — skipped")
                        continue
                result = apply_one(db, r, profile, browser, live_now, show, log)
                stats[result] = stats.get(result, 0) + 1
        finally:
            browser.close()
    log(f"  auto-apply: {stats}")
    return stats
