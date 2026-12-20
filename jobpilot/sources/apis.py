"""Free public job APIs (verified live 2026-12-17).

Terms: RemoteOK asks for a link back to RemoteOK; Remotive asks that its jobs not be
re-published to third-party sites. JobPilot only uses them for the user's personal
search and links every job to its original page.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from html import unescape

from ..models import Job
from ..titles import matches_any
from ._http import get_json, html_to_text, parse_salary, session


def _ts_to_date(v) -> str | None:
    try:
        return datetime.fromtimestamp(int(v), timezone.utc).date().isoformat()
    except (TypeError, ValueError, OSError):
        return None


def _num(v) -> float | None:
    try:
        f = float(v)
        return f if f > 0 else None
    except (TypeError, ValueError):
        return None


def remoteok(profile, log) -> list[Job]:
    data = get_json(session(), "https://remoteok.com/api")
    out = []
    for j in data[1:] if isinstance(data, list) else []:
        if not isinstance(j, dict) or not j.get("position"):
            continue
        if not matches_any(j["position"], profile.search.titles):
            continue
        out.append(Job(
            url=j.get("url") or j.get("apply_url", ""), title=j["position"], company=j.get("company", ""),
            source="remoteok", location=j.get("location") or "Remote", remote=True,
            description=html_to_text(j.get("description", "")),
            salary_min=_num(j.get("salary_min")), salary_max=_num(j.get("salary_max")),
            currency="USD" if _num(j.get("salary_min")) else "",
            posted_at=(j.get("date") or "")[:10] or None, apply_url=j.get("apply_url", ""),
        ))
    return out


def remotive(profile, log) -> list[Job]:
    # Checked 2026-12-17: the free API ignores `search` and returns the same small set of
    # latest jobs for every query, so one call + local title filtering is enough.
    s = session()
    out, seen = [], set()
    for _ in (0,):
        data = get_json(s, "https://remotive.com/api/remote-jobs", {"limit": 100})
        for j in data.get("jobs", []):
            if j["url"] in seen or not matches_any(j.get("title", ""), profile.search.titles):
                continue
            seen.add(j["url"])
            lo, hi = parse_salary(j.get("salary", ""))
            out.append(Job(
                url=j["url"], title=j["title"], company=j.get("company_name", ""), source="remotive",
                location=j.get("candidate_required_location") or "Remote", remote=True,
                description=html_to_text(j.get("description", "")), salary_min=lo, salary_max=hi,
                currency="USD" if lo else "", posted_at=(j.get("publication_date") or "")[:10] or None,
            ))
    return out


def himalayas(profile, log) -> list[Job]:
    s = session()
    out, seen = [], set()
    country = "US" if profile.search.country.upper() in ("USA", "US", "UNITED STATES") else ""
    for title in profile.search.titles[:8]:
        for page in (1, 2, 3):
            params = {"q": title, "page": page}
            if country:
                params["country"] = country
            data = get_json(s, "https://himalayas.app/jobs/api/search", params)
            jobs = data.get("jobs", [])
            for j in jobs:
                url = j.get("applicationLink") or j.get("guid")
                if not url or url in seen or not matches_any(j.get("title", ""), profile.search.titles):
                    continue
                seen.add(url)
                locs = j.get("locationRestrictions") or []
                out.append(Job(
                    url=url, title=j["title"], company=j.get("companyName", ""), source="himalayas",
                    location="Remote · " + " · ".join(locs[:6]) if locs else "Remote", remote=True,
                    description=html_to_text(j.get("description", "")),
                    salary_min=_num(j.get("minSalary")), salary_max=_num(j.get("maxSalary")),
                    currency=j.get("currency") or "", posted_at=_ts_to_date(j.get("pubDate")),
                    extra={"location_restrictions": locs},
                ))
            if len(jobs) < 20:
                break
    return out


def jobicy(profile, log) -> list[Job]:
    params = {"count": 100}
    if profile.search.country.upper() in ("USA", "US", "UNITED STATES"):
        params["geo"] = "usa"
    data = get_json(session(), "https://jobicy.com/api/v2/remote-jobs", params)
    out = []
    for j in data.get("jobs", []):
        if not matches_any(j.get("jobTitle", ""), profile.search.titles):
            continue
        out.append(Job(
            url=j["url"], title=j["jobTitle"], company=j.get("companyName", ""), source="jobicy",
            location="Remote · " + (j.get("jobGeo") or ""), remote=True,
            description=html_to_text(j.get("jobDescription", "")),
            salary_min=_num(j.get("salaryMin")), salary_max=_num(j.get("salaryMax")),
            currency=j.get("salaryCurrency") or "", posted_at=(j.get("pubDate") or "")[:10] or None,
        ))
    return out


def arbeitnow(profile, log) -> list[Job]:
    data = get_json(session(), "https://www.arbeitnow.com/api/job-board-api")
    out = []
    for j in data.get("data", []):
        if not matches_any(j.get("title", ""), profile.search.titles):
            continue
        out.append(Job(
            url=j["url"], title=j["title"], company=j.get("company_name", ""), source="arbeitnow",
            location=j.get("location", ""), remote=bool(j.get("remote")),
            description=html_to_text(j.get("description", "")),
            posted_at=_ts_to_date(j.get("created_at")),
        ))
    return out


_HN_URL = re.compile(r'href="([^"]+)"')


def hn_whos_hiring(profile, log) -> list[Job]:
    """Latest 'Ask HN: Who is hiring?' thread. First line is usually
    'Company | Role(s) | Location | Remote | Salary'."""
    s = session()
    hits = get_json(s, "https://hn.algolia.com/api/v1/search_by_date",
                    {"tags": "story,author_whoishiring", "hitsPerPage": 5})["hits"]
    story = next((h for h in hits if "who is hiring" in h["title"].lower()), None)
    if not story:
        return []
    sid = story["objectID"]
    comments = get_json(s, "https://hn.algolia.com/api/v1/search",
                        {"tags": f"comment,story_{sid}", "hitsPerPage": 1000})["hits"]
    out = []
    for c in comments:
        if str(c.get("parent_id")) != sid or not c.get("comment_text"):
            continue  # only top-level posts are job ads
        text = html_to_text(c["comment_text"])
        first = text.split("\n", 1)[0]
        if "|" not in first:
            continue
        if not matches_any(first, profile.search.titles):
            continue
        parts = [p.strip() for p in first.split("|")]
        company = parts[0][:80]
        role = next((p for p in parts[1:] if matches_any(p, profile.search.titles)), parts[1] if len(parts) > 1 else first)
        location = " · ".join(p for p in parts[1:] if p != role)[:200]
        links = _HN_URL.findall(c["comment_text"])
        lo, hi = parse_salary(first)
        out.append(Job(
            url=f"https://news.ycombinator.com/item?id={c['objectID']}", title=role[:150], company=company,
            source="hn", location=location, description=text, salary_min=lo, salary_max=hi,
            currency="USD" if lo else "", posted_at=(c.get("created_at") or "")[:10] or None,
            apply_url=unescape(links[0]) if links else "",
            extra={"hn_thread": sid},
        ))
    return out
