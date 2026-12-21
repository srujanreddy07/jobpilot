"""Hard filters. A filtered job is kept with a reason (never re-processed, visible in UI).

Principle: when data is missing, PASS (don't drop a good job for an empty field);
only filter on positive evidence.
"""
from __future__ import annotations

import re
from datetime import date, timedelta

from .titles import title_ok

US_STATES = {
    "AL": "alabama", "AK": "alaska", "AZ": "arizona", "AR": "arkansas", "CA": "california",
    "CO": "colorado", "CT": "connecticut", "DE": "delaware", "FL": "florida", "GA": "georgia",
    "HI": "hawaii", "ID": "idaho", "IL": "illinois", "IN": "indiana", "IA": "iowa", "KS": "kansas",
    "KY": "kentucky", "LA": "louisiana", "ME": "maine", "MD": "maryland", "MA": "massachusetts",
    "MI": "michigan", "MN": "minnesota", "MS": "mississippi", "MO": "missouri", "MT": "montana",
    "NE": "nebraska", "NV": "nevada", "NH": "new hampshire", "NJ": "new jersey", "NM": "new mexico",
    "NY": "new york", "NC": "north carolina", "ND": "north dakota", "OH": "ohio", "OK": "oklahoma",
    "OR": "oregon", "PA": "pennsylvania", "RI": "rhode island", "SC": "south carolina",
    "SD": "south dakota", "TN": "tennessee", "TX": "texas", "UT": "utah", "VT": "vermont",
    "VA": "virginia", "WA": "washington", "WV": "west virginia", "WI": "wisconsin", "WY": "wyoming",
    "DC": "district of columbia",
}
_US_CITIES = ["new york", "nyc", "san francisco", "bay area", "seattle", "austin", "boston", "chicago",
              "los angeles", "denver", "atlanta", "silicon valley", "washington dc", "miami", "dallas"]
_US_WORDS = re.compile(
    r"\b(united states|usa|u\.s\.a?\.?|us|america|americas|north america|" + "|".join(
        re.escape(n) for n in US_STATES.values() if n != "georgia") + "|" + "|".join(map(re.escape, _US_CITIES)) + r")\b",
    re.I)
_US_STATE_ABBR = re.compile(r",\s*(" + "|".join(US_STATES) + r")\b")          # case-sensitive: ", TX"
_ANYWHERE = re.compile(r"\b(anywhere|worldwide|global|globally|any location)\b", re.I)
_FOREIGN = re.compile(r"\b(" + "|".join([
    "india", "bengaluru", "bangalore", "hyderabad", "pune", "chennai", "mumbai", "delhi", "noida", "gurgaon",
    "gurugram", "united kingdom", "uk", "england", "london", "manchester", "scotland", "ireland", "dublin",
    "canada", "toronto", "vancouver", "montreal", "ontario", "germany", "berlin", "munich", "france", "paris",
    "netherlands", "amsterdam", "spain", "madrid", "barcelona", "portugal", "lisbon", "poland", "warsaw",
    "krakow", "romania", "ukraine", "europe", "emea", "apac", "latam", "singapore", "japan", "tokyo",
    "china", "australia", "sydney", "melbourne", "new zealand", "brazil", "sao paulo", "mexico",
    "argentina", "colombia", "chile", "philippines", "vietnam", "israel", "tel aviv", "pakistan",
    "nigeria", "kenya", "egypt", "south africa", "uae", "dubai", "sweden", "stockholm", "denmark",
    "norway", "finland", "switzerland", "zurich", "austria", "belgium", "italy", "czech", "estonia",
]) + r")\b", re.I)


_BRACKETED = re.compile(r"[\(\[]([^)\]]+)[\)\]]|[-–—|,]\s*([^-–—|,]+)$")


def _title_region(title: str) -> str:
    """A foreign region written in the title's brackets/suffix, e.g. '(LATAM)', '- India'."""
    for m in _BRACKETED.finditer(title or ""):
        part = (m.group(1) or m.group(2) or "").strip()
        if part and _FOREIGN.search(part) and not (_US_WORDS.search(part) or _ANYWHERE.search(part)):
            return part[:40]
    return ""


def location_ok_us(location: str) -> tuple[bool, str]:
    loc = (location or "").strip()
    if not loc:
        return True, ""
    if _US_WORDS.search(loc) or _US_STATE_ABBR.search(loc) or _ANYWHERE.search(loc):
        return True, ""
    if _FOREIGN.search(loc):
        return False, f"location outside US: {loc[:60]}"
    return True, ""   # unknown place (e.g. "Remote", "Springfield") → don't penalize


_LEVELS = [
    ("intern", re.compile(r"\b(intern|internship|co-?op)\b", re.I)),
    ("manager", re.compile(r"\b(manager|director|head of|vp|vice president)\b", re.I)),
    ("staff", re.compile(r"\b(staff|principal|distinguished|architect)\b", re.I)),
    ("senior", re.compile(r"\b(senior|sr\.?|lead|iii|iv)\b", re.I)),
    ("entry", re.compile(r"\b(junior|jr\.?|entry[- ]level|new grad|graduate|associate|i)\b(?!\w)", re.I)),
]


def infer_level(title: str) -> str:
    for name, rx in _LEVELS:
        if rx.search(title or ""):
            return name
    return "mid"


_NO_SPONSOR = re.compile(
    r"(not (able|going) to (provide |offer )?sponsor|unable to (provide |offer )?sponsor|"
    r"(will|can|do(es)?) not (provide |offer )?sponsor|no (visa )?sponsorship|"
    r"without (the need for )?(current or future )?(visa )?sponsorship|"
    r"must be a u\.?s\.? citizen|u\.?s\.? citizenship (is )?required|security clearance (is )?required|"
    r"active (secret|ts/sci|top secret) clearance)", re.I)


# Eligibility the AI scorer kept flagging — caught here for free, before any AI call.
_CITIZEN_ONLY = re.compile(
    r"must be a u\.?s\.? citizen|u\.?s\.? citizenship (is )?required|(only|must be) (a )?u\.?s\.? citizens?|"
    r"\bu\.?s\.? persons?\b|\bitar\b|export[- ]control(led)? .{0,40}(citizen|person)|"
    r"(secret|top secret|ts/sci|public trust) (security )?clearance|security clearance (is )?required|"
    r"active (secret|ts/sci|top secret) clearance|(ability|able|eligible) to (obtain|get) (a |an )?"
    r"(security|secret|ts/sci|top secret|government) clearance", re.I)
_STUDENT_ONLY = re.compile(
    r"(currently|must be) (enrolled|pursuing)|return(ing)? to school|(graduat\w+|class of) .{0,30}\b20(2[7-9])\b|"
    r"\b20(2[7-9]) graduat|rising (junior|senior)|pursuing (a|an|your) (bachelor|master|ph\.?d)", re.I)
_YEARS = re.compile(
    # (?<![\d.]) so "1.5–2 years" is not read as "5–2 years".
    r"(?:(?:minimum|at least|min\.?)\s+(?:of\s+)?(?<![\d.])(\d{1,2})(?![\d.])\s*\+?\s*years?)|"
    r"(?:(?<![\d.])(\d{1,2})\s*\+\s*years?)|(?:(?<![\d.])(\d{1,2})\s*(?:or more|plus)\s+years?)|"
    r"(?:(?<![\d.])(\d{1,2})\s*(?:-|–|to)\s*\d{1,2}(?:\.\d)?\s+years?)", re.I)


def required_years(text: str) -> int | None:
    """The smallest experience requirement stated ("3+ years", "minimum of 4 years", "2-5 years" → 2).
    The smallest, so "5+ years preferred, 2+ required" counts as 2."""
    found = []
    for m in _YEARS.finditer(text or ""):
        ctx = (text[m.end(): m.end() + 60]).lower()
        if "experience" not in ctx and "exp" not in ctx and "professional" not in ctx:
            continue        # "3+ years" of something else (e.g. a company's age)
        n = next(int(g) for g in m.groups() if g)
        if 0 < n < 30:
            found.append(n)
    return min(found) if found else None


def citizen_only(text: str) -> bool:
    return bool(_CITIZEN_ONLY.search(text or ""))


_GRADS_WELCOME = re.compile(r"or (have )?(completed|graduated|recent(ly)?)|recent grad|have (completed|graduated)|"
                            r"\b2025\b|\b2026\b|or equivalent", re.I)


def student_only(text: str) -> bool:
    """Only if the sentence that asks for students doesn't also let recent graduates in
    ("currently enrolled OR have completed…", "a 2025, 2026, or early 2027 graduate")."""
    text = text or ""
    for m in _STUDENT_ONLY.finditer(text):
        start = max(text.rfind("\n", 0, m.start()), text.rfind(". ", 0, m.start())) + 1
        ends = [i for i in (text.find("\n", m.end()), text.find(". ", m.end())) if i != -1]
        sentence = text[start: min(ends) if ends else len(text)]
        if not _GRADS_WELCOME.search(sentence):
            return True
    return False


def says_no_sponsorship(text: str) -> bool:
    return bool(_NO_SPONSOR.search(text or ""))


def is_us(profile) -> bool:
    return profile.search.country.strip().upper() in ("USA", "US", "UNITED STATES")


def _get(row, key):
    try:
        return row[key]
    except (KeyError, IndexError):
        return None


def check(job, profile, today: date | None = None) -> tuple[bool, str]:
    """job: a sqlite Row or dict with jobs-table columns. Returns (passes, reason)."""
    s = profile.search
    ok, why = title_ok(job["title"], s.titles, s.exclude_titles)
    if not ok:
        return False, why

    company = (job["company"] or "").lower()
    for bad in s.blacklist_companies:
        if bad.lower() and bad.lower() in company:
            return False, f"blacklisted company: {bad}"

    if job["posted_at"]:
        try:
            posted = date.fromisoformat(job["posted_at"][:10])
            # Jobs read straight from a company's live board are still open, so they get a longer window.
            max_age = s.max_age_days_live_board if _get(job, "source") in ("yc", "careerops-sweep") else s.max_age_days
            if posted < (today or date.today()) - timedelta(days=max_age):
                return False, f"posted {posted.isoformat()}, older than {max_age} days"
        except ValueError:
            pass

    remote = job["remote"]
    if s.remote == "remote_only" and remote == 0:
        return False, "not remote"
    if s.remote == "remote_only" and remote is None and not re.search(r"remote", job["location"] or "", re.I):
        return False, "not remote"
    if s.remote == "no_remote" and remote == 1:
        return False, "remote (you asked for on-site)"

    if is_us(profile):
        ok, why = location_ok_us(job["location"])
        if not ok:
            return False, why
        # Region in the title beats a generic location field: "Backend Engineer (LATAM)"
        region = _title_region(job["title"])
        if region:
            return False, f"title targets {region}"

    if s.min_salary and job["salary_max"] and job["salary_max"] < s.min_salary:
        return False, f"salary up to {int(job['salary_max']):,} < your minimum {s.min_salary:,}"

    if s.experience_levels:
        lvl = infer_level(job["title"])
        if lvl != "mid" and lvl not in s.experience_levels:
            return False, f"level '{lvl}' not in {s.experience_levels}"

    wa = profile.candidate.work_authorization
    if wa.filter_no_sponsorship_jobs and wa.needs_sponsorship and says_no_sponsorship(job["description"]):
        return False, "job says it does not sponsor visas"
    desc = job["description"] or ""
    # Citizenship / clearance is about who you ARE, not the sponsorship answer: always applies unless
    # your status is citizen.
    if is_us(profile) and not re.search(r"citizen", wa.status or "", re.I) and citizen_only(desc):
        return False, "requires U.S. citizenship / security clearance"
    if not s.include_student_roles and student_only(desc):
        return False, "for current students only"
    yrs = required_years(desc)
    if s.max_years_required is not None and yrs is not None and yrs > s.max_years_required:
        return False, f"requires {yrs}+ years of experience"

    return True, ""
