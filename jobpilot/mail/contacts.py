"""Find a published recruiting contact for a company.

Only addresses that are PUBLISHED somewhere are ever used for sending:
  1. emails written in the job posting itself (often the recruiter's own address),
  2. emails on the company's own website (/careers, /jobs, /about, /contact, /team…),
     honouring robots.txt, at most a few pages,
  3. optionally hunter.io (free tier) with your own API key — only results Hunter marks verified.
Guessed patterns (first.last at the company domain) are never sent to: guesses bounce, and bounces hurt
your mailbox's reputation so your real applications land in spam.
"""
from __future__ import annotations

import os
import re
import urllib.robotparser
from urllib.parse import urljoin, urlparse

import requests

from ..db import DB, now
from ..models import normalize_company
from ..sources._http import UA

EMAIL_RX = re.compile(r"(?<![\w.+-])[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,24}(?![\w-])")
NEVER = re.compile(r"^(no-?reply|do-?not-?reply|privacy|legal|security|abuse|support|help|billing|sales|press|media|"
                   r"accommodat\w*|eeo|compliance|gdpr|dpo|unsubscribe|webmaster|postmaster|admin|investor\w*|ir|"
                   r"info|hello|contact|team|marketing|partners?|feedback|orders?|accounts?|finance|ap|example)@", re.I)
GOOD_ROLE = re.compile(r"^(recruit\w*|talent\w*|careers?|jobs?|hiring|people|hr|join\w*|apply|work\w*)@", re.I)
SKIP_DOMAINS = re.compile(r"(greenhouse|lever\.co|ashbyhq|workday|icims|smartrecruiters|jobvite|indeed|linkedin|glassdoor|"
                          r"sentry|wixpress|example\.|domain\.com|email\.com|yourcompany|company\.com|jobs\.com|\.png|\.jpg)", re.I)
PAGES = ["", "careers", "jobs", "about", "contact", "team", "company", "about-us", "join-us"]


def company_key(company: str) -> str:
    return normalize_company(company)


NEVER_IN = re.compile(r"accommodat|assist|eeo|complian|privacy|legal|no-?reply|donotreply|security|abuse|gdpr|unsubscribe|"
                      r"benefit|payroll|ethic|whistle|fraud|disabilit|ada\b|verify|background|i9|everify", re.I)


_NOT_RECRUITER_CONTEXT = re.compile(
    r"accommodat|disabilit|accessib|reasonable adjust|assistance (with|completing|in completing)|"
    r"(help|trouble|difficult\w*|issues?) (with|applying|completing)|technical (issue|difficult)|"
    r"\beeo\b|equal (employment )?opportunity|fraud|scam|phishing|privacy|data (protection|request)|"
    r"background check|e-?verify|benefits? (question|plan)|payroll|whistle", re.I)


def _rank(addr: str, name_hint: str = "", context: str = "") -> int:
    local = addr.split("@")[0].lower()
    if NEVER.match(addr) or NEVER_IN.search(local):
        return -1
    r = 0
    if re.search(r"recruit|talent|sourc", context, re.I):
        r += 40                                           # "contact our recruiter Jane at …"
    if GOOD_ROLE.match(addr):
        r += 30
    if re.fullmatch(r"[a-z]+([._-][a-z]+)?", local) and not GOOD_ROLE.match(addr):
        r += 20                                           # a named person
    return r


def from_text(text: str, company_domain: str | None = None) -> list[tuple[str, int, str]]:
    """(email, rank, context) found in free text such as a job posting."""
    out = {}
    for m in EMAIL_RX.finditer(text or ""):
        e = m.group(0).strip(".").lower()
        if SKIP_DOMAINS.search(e):
            continue
        ctx = text[max(0, m.start() - 60): m.start()]   # words just before the address
        r = _rank(e, context=ctx)
        if r < 0:
            continue
        # The sentence around the address says what it is for. An accommodation / accessibility /
        # application-help / fraud contact is never a recruiter: a job pitch there is inappropriate.
        s0 = 0
        for sep in (". ", "? ", "! ", "\n"):
            i = text.rfind(sep, 0, m.start())
            if i != -1:
                s0 = max(s0, i + len(sep))
        s0 = max(s0, m.start() - 400)
        prev = [p.end() for p in EMAIL_RX.finditer(text, s0, m.start())]
        lead_in = text[(prev[-1] if prev else s0): m.start()]     # words leading up to THIS address
        if _NOT_RECRUITER_CONTEXT.search(lead_in):
            continue
        if company_domain and e.endswith("@" + company_domain):
            r += 10
        out[e] = max(out.get(e, (0, ""))[0], r), " ".join(ctx.split())
    return sorted(((e, r, c) for e, (r, c) in out.items()), key=lambda x: -x[1])


def company_domain(job) -> str | None:
    """Best guess at the employer's own web domain, from links that aren't job boards."""
    cands = []
    for u in (job["url"], job["apply_url"]):
        h = urlparse(u or "").hostname or ""
        if h and not SKIP_DOMAINS.search(h) and "ycombinator" not in h and "remote" not in h:
            cands.append(h)
    for m in re.finditer(r"https?://(?:www\.)?([a-z0-9-]+(?:\.[a-z0-9-]+)+)", (job["description"] or "").lower()):
        h = m.group(1)
        if not SKIP_DOMAINS.search(h) and not re.search(r"(youtube|twitter|x\.com|facebook|instagram|medium|github|"
                                                        r"google|bit\.ly|ycombinator|wikipedia|apple\.com)", h):
            cands.append(h)
    key = re.sub(r"[^a-z0-9]", "", company_key(job["company"]))
    for h in cands:
        parts = h.split(".")
        root = ".".join(parts[-2:])
        if key and key[:5] in root.replace("-", ""):
            return root
    return None   # never guess a domain: a wrong guess (world.com for 'World Class Industries') emails a stranger


def _robots_ok(base: str) -> urllib.robotparser.RobotFileParser | None:
    rp = urllib.robotparser.RobotFileParser()
    try:
        r = requests.get(urljoin(base, "/robots.txt"), timeout=10, headers={"User-Agent": UA})
        rp.parse(r.text.splitlines() if r.status_code == 200 else [])
    except requests.RequestException:
        rp.parse([])
    return rp


def from_website(domain: str, max_pages: int = 6) -> list[tuple[str, int, str]]:
    base = f"https://{domain}/"
    rp = _robots_ok(base)
    found: dict[str, tuple[int, str]] = {}
    for p in PAGES[:max_pages]:
        url = urljoin(base, p)
        if rp and not rp.can_fetch(UA, url):
            continue
        try:
            r = requests.get(url, timeout=12, headers={"User-Agent": UA}, allow_redirects=True)
        except requests.RequestException:
            continue
        if r.status_code != 200 or "html" not in r.headers.get("content-type", ""):
            continue
        text = re.sub(r"<[^>]+>", " ", r.text.replace("mailto:", " "))
        for e, rank, ctx in from_text(text, domain):
            if e.endswith("@" + domain) or e.split("@")[1].endswith("." + domain):
                if rank > found.get(e, (-1, ""))[0]:
                    found[e] = (rank, url)
    return sorted(((e, r, u) for e, (r, u) in found.items()), key=lambda x: -x[1])


def from_hunter(domain: str) -> list[tuple[str, int, str, str, str]]:
    key = os.environ.get(os.environ.get("JOBPILOT_HUNTER_ENV", "HUNTER_API_KEY"), "")
    if not key:
        return []
    try:
        r = requests.get("https://api.hunter.io/v2/domain-search", timeout=20,
                         params={"domain": domain, "department": "hr", "limit": 10, "api_key": key})
        data = r.json().get("data") or {}
    except (requests.RequestException, ValueError):
        return []
    out = []
    for e in data.get("emails", []):
        ver = (e.get("verification") or {}).get("status")
        if ver != "valid" or (e.get("confidence") or 0) < 80:
            continue
        pos = e.get("position") or ""
        rank = 50 if re.search(r"recruit|talent|sourc", pos, re.I) else 25
        out.append((e["value"].lower(), rank, f"{e.get('first_name') or ''} {e.get('last_name') or ''}".strip(), pos,
                    "hunter.io (verified)"))
    return out


def discover(db: DB, job, log=print, web: bool = True) -> dict | None:
    """Find and store contacts for this job's company; return the best usable one (or None)."""
    key = company_key(job["company"])
    dom = company_domain(job)

    def add(email_, rank, source, url="", name="", role=""):
        db.conn.execute("INSERT INTO contacts(company_key,email,name,role,source,source_url,rank,created_at) "
                        "VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(company_key,email) DO UPDATE SET "
                        "rank=MAX(contacts.rank, excluded.rank) WHERE contacts.rank > -100",
                        (key, email_, name, role, source, url, rank, now()))

    for e, r, ctx in from_text(job["description"] or "", dom):
        add(e, r + 15, "job posting", job["url"] or "")      # written in the posting itself → most relevant
    have = db.conn.execute("SELECT COUNT(*) FROM contacts WHERE company_key=? AND rank>0", (key,)).fetchone()[0]
    if not have and dom and web:
        for e, r, url in from_website(dom):
            add(e, r, "company website", url)
        for e, r, name, role, src in from_hunter(dom):
            add(e, r, src, f"https://{dom}", name, role)
    row = db.conn.execute("SELECT * FROM contacts WHERE company_key=? AND rank>0 ORDER BY rank DESC LIMIT 1",
                          (key,)).fetchone()
    return dict(row) if row else None
