"""Y Combinator startups that are hiring right now.

Data: the public YC company directory mirror (github.com/yc-oss/api, `hiring.json`), refreshed daily
upstream. A YC batch is a funding event (every company gets YC's standard investment at the batch), so
recent batches = recently funded startups that are growing their teams.

For each hiring company, JobPilot finds its public Ashby / Greenhouse / Lever board once a week (cached),
then reads open roles from those boards' public JSON APIs every run. Companies that only post on YC's own
"Work at a Startup" site are skipped: that site needs a login and does not allow automated use.
"""
from __future__ import annotations

import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from urllib.parse import urlparse

from .. import paths
from ..models import Job
from ..titles import matches_any
from ._http import html_to_text, session

HIRING_URL = "https://yc-oss.github.io/api/companies/hiring.json"
BOARD_API = {
    "ashby": "https://api.ashbyhq.com/posting-api/job-board/{}",
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/{}/jobs",
    "lever": "https://api.lever.co/v0/postings/{}?mode=json",
}
REFRESH_DAYS = 7


def _cache_path():
    p = paths.data_home() / "cache"
    p.mkdir(parents=True, exist_ok=True)
    return p / "yc_boards.json"


def batch_year(batch: str) -> int:
    m = re.search(r"(20\d\d)", batch or "")
    return int(m.group(1)) if m else 0


def _slugs(c: dict) -> list[str]:
    out = [c.get("slug", "").lower(), re.sub(r"[^a-z0-9]", "", (c.get("name") or "").lower())]
    host = urlparse(c.get("website") or "").hostname or ""
    if host:
        out.append(host.removeprefix("www.").split(".")[0])
    return list(dict.fromkeys(s for s in out if s))


def _jobs_from(s, ats: str, board: str) -> list:
    try:
        url = BOARD_API[ats].format(board)
        if ats == "greenhouse":
            url += "?content=true"
        r = s.get(url, timeout=15)
        if r.status_code != 200:
            return []
        d = r.json()
        return d.get("jobs", []) if isinstance(d, dict) else d
    except Exception:  # noqa: BLE001 — one broken board must not stop the source
        return []


def _find_board(s, c: dict) -> tuple[str, str] | None:
    for slug in _slugs(c):
        for ats in BOARD_API:
            if _jobs_from(s, ats, slug):
                return ats, slug
    return None


def load_boards(log, force: bool = False) -> list[dict]:
    """[{name, batch, team_size, one_liner, ats, board}] for hiring YC companies with a public board."""
    cp = _cache_path()
    if cp.exists() and not force:
        cached = json.loads(cp.read_text())
        if time.time() - cached.get("fetched", 0) < REFRESH_DAYS * 86400:
            return cached["boards"]
    s = session()
    companies = s.get(HIRING_URL, timeout=60).json()
    log(f"    yc: {len(companies)} hiring YC companies — finding their job boards (weekly)…")
    with ThreadPoolExecutor(16) as ex:
        found = list(ex.map(lambda c: _find_board(s, c), companies))
    boards = [{"name": c["name"], "batch": c.get("batch", ""), "team_size": c.get("team_size"),
               "one_liner": c.get("one_liner", ""), "ats": f[0], "board": f[1]}
              for c, f in zip(companies, found) if f]
    cp.write_text(json.dumps({"fetched": time.time(), "boards": boards}))
    return boards


def _to_job(ats: str, j: dict, co: dict) -> Job | None:
    about = f"[YC {co['batch']} startup, ~{co.get('team_size') or '?'} people — {co.get('one_liner', '')}]\n\n"
    if ats == "ashby":
        if j.get("isListed") is False:
            return None
        return Job(url=j.get("jobUrl", ""), apply_url=j.get("applyUrl", ""), title=j.get("title", ""),
                   company=co["name"], source="yc", location=j.get("location", ""),
                   remote=bool(j.get("isRemote")) or None,
                   description=about + (j.get("descriptionPlain") or html_to_text(j.get("descriptionHtml") or "")),
                   posted_at=(j.get("publishedAt") or "")[:10] or None)
    if ats == "greenhouse":
        return Job(url=j.get("absolute_url", ""), title=j.get("title", ""), company=co["name"], source="yc",
                   location=(j.get("location") or {}).get("name", ""),
                   description=about + html_to_text(j.get("content") or ""),
                   posted_at=(j.get("first_published") or j.get("updated_at") or "")[:10] or None)
    created = j.get("createdAt")
    return Job(url=j.get("hostedUrl", ""), apply_url=j.get("applyUrl", ""), title=j.get("text", ""),
               company=co["name"], source="yc", location=(j.get("categories") or {}).get("location", ""),
               description=about + (j.get("descriptionPlain") or "") + "\n" + "\n".join(
                   html_to_text(x.get("content", "")) for x in j.get("lists", [])),
               posted_at=datetime.fromtimestamp(created / 1000, timezone.utc).date().isoformat() if created else None)


def fetch(profile, log) -> list[Job]:
    cfg = profile.sources.yc
    boards = [b for b in load_boards(log) if batch_year(b["batch"]) >= cfg.min_batch_year]
    s = session()

    def pull(co):
        out = []
        for j in _jobs_from(s, co["ats"], co["board"]):
            title = j.get("title") or j.get("text") or ""
            if matches_any(title, profile.search.titles):
                job = _to_job(co["ats"], j, co)
                if job and job.url:
                    out.append(job)
        return out

    with ThreadPoolExecutor(16) as ex:
        jobs = [j for chunk in ex.map(pull, boards) for j in chunk]
    log(f"    yc: {len(boards)} funded-since-{cfg.min_batch_year} YC startups with public boards → "
        f"{len(jobs)} matching roles")
    return jobs
