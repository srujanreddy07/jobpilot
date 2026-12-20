"""Job record + URL canonicalization + dedup keys (PLAN R2)."""
from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

# Query params that only track clicks and never identify a posting.
_TRACKING_PARAMS = re.compile(
    r"^(utm_.*|ref|refid|referrer|source|src|gh_src|lever-source.*|lever-origin|"
    r"trk|trackingid|fbclid|gclid|mc_.*|_hs.*|campaign|from|tk|vjk|ccid)$",
    re.I,
)
# Params that DO identify a posting and must be kept.
_KEEP_PARAMS = {"gh_jid", "jk", "jobid", "job_id", "id", "jid", "pid", "q"}


def canonical_url(url: str) -> str:
    url = (url or "").strip()
    if not url:
        return ""
    try:
        parts = urlsplit(url)
    except ValueError:
        return url
    scheme = "https" if parts.scheme in ("http", "https", "") else parts.scheme
    host = (parts.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    path = re.sub(r"/+", "/", parts.path).rstrip("/") or "/"
    # Lever/Ashby "/apply" suffix points at the same posting.
    path = re.sub(r"/apply$", "", path)
    query = [
        (k, v) for k, v in parse_qsl(parts.query, keep_blank_values=False)
        if k.lower() in _KEEP_PARAMS or not _TRACKING_PARAMS.match(k)
    ]
    query.sort()
    return urlunsplit((scheme, host, path, urlencode(query), ""))


def job_id_for(url: str) -> str:
    return hashlib.sha1(canonical_url(url).encode()).hexdigest()[:16]


# Only words that describe WHERE, never WHAT: "Engineer - Payments" and
# "Engineer - Infra" are different jobs and must stay distinct.
_TITLE_NOISE = re.compile(r"\b(remote|hybrid|onsite|on-site|usa|united states)\b", re.I)
_LEVEL_WORDS = {"sr": "senior", "jr": "junior", "snr": "senior", "eng": "engineer", "swe": "software engineer"}


def _fold(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode()
    s = s.lower()
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return " ".join(_LEVEL_WORDS.get(w, w) for w in s.split())


def normalize_company(name: str) -> str:
    s = _fold(name)
    s = re.sub(r"\b(inc|llc|ltd|corp|corporation|co|company|gmbh|plc|technologies|labs)\b", " ", s)
    return " ".join(s.split())


def normalize_title(title: str) -> str:
    t = re.sub(r"\(.*?\)|\[.*?\]", " ", title or "")
    t = _TITLE_NOISE.sub(" ", t)
    return _fold(t)


_WORKPLACE_PREFIX = re.compile(
    r"^\s*(hybrid|remote|on[\s-]?site|in[\s-]?office|flexible)\s*(\(.*?\))?\s*[-–—:/,]?\s*", re.I)


def first_city(location: str) -> str:
    """'Hybrid - San Francisco, New York City' and 'San Francisco, CA, USA' → 'san francisco'."""
    loc = (location or "").split(";")[0].split("·")[0].split("|")[0]
    stripped = _WORKPLACE_PREFIX.sub("", loc)
    loc = stripped if stripped.strip() else loc   # plain "Remote" stays "remote"
    return _fold(loc.split(",")[0])


# Bump whenever normalize_*/first_city change: stored keys are recomputed on next open.
DEDUP_KEY_VERSION = 2


def dedup_key(company: str, title: str, location: str) -> str:
    return f"{normalize_company(company)}|{normalize_title(title)}|{first_city(location)}"


def detect_ats(url: str) -> str:
    u = (url or "").lower()
    if "greenhouse.io" in u or "gh_jid=" in u:
        return "greenhouse"
    if "lever.co" in u:
        return "lever"
    if "ashbyhq.com" in u:
        return "ashby"
    if "myworkdayjobs.com" in u or "myworkdaysite.com" in u:
        return "workday"
    if "smartrecruiters.com" in u:
        return "smartrecruiters"
    if "workable.com" in u:
        return "workable"
    if "bamboohr.com" in u:
        return "bamboohr"
    if "indeed.com" in u:
        return "indeed"
    if "linkedin.com" in u:
        return "linkedin"
    if "glassdoor.com" in u:
        return "glassdoor"
    return "other"


# Higher = better copy to keep when the same job appears on several sources:
# a direct ATS link has the real apply form and a full JD.
ATS_PREFERENCE = {
    "greenhouse": 10, "lever": 10, "ashby": 10, "workday": 8, "smartrecruiters": 8,
    "workable": 8, "other": 5, "indeed": 3, "glassdoor": 2, "linkedin": 1,
}


@dataclass
class Job:
    url: str
    title: str
    company: str
    source: str
    location: str = ""
    description: str = ""
    remote: bool | None = None
    salary_min: float | None = None
    salary_max: float | None = None
    currency: str = ""
    posted_at: str | None = None      # ISO date
    apply_url: str = ""
    extra: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.title = (self.title or "").strip()
        self.company = (self.company or "").strip()
        self.location = (self.location or "").strip()
        if isinstance(self.posted_at, (datetime, date)):
            self.posted_at = self.posted_at.isoformat()[:10]
        if self.remote is None and re.search(r"\bremote\b", f"{self.location} {self.title}", re.I):
            self.remote = True

    @property
    def canonical(self) -> str:
        return canonical_url(self.url)

    @property
    def id(self) -> str:
        return job_id_for(self.url)

    @property
    def key(self) -> str:
        return dedup_key(self.company, self.title, self.location)

    @property
    def ats(self) -> str:
        return detect_ats(self.apply_url or self.url)

    def is_valid(self) -> bool:
        return bool(self.url.startswith("http") and self.title and self.company)
