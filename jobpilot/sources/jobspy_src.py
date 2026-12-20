"""JobSpy adapter: Indeed, Glassdoor (+ LinkedIn/ZipRecruiter/Google, opt-in).

Tested 2026-12-17 from a home IP: Indeed ✅ (with descriptions), Glassdoor ✅ (no
descriptions), LinkedIn ❌ 429, ZipRecruiter ❌, Google ❌. Blocked sites are reported
per-site; the rest still count.
"""
from __future__ import annotations

import json
import subprocess
import sys

from ..models import Job
from ..titles import matches_any
from ._http import SourceError


def fetch(profile, log) -> list[Job]:
    cfg = profile.sources.jobspy
    req = {
        "sites": cfg.sites,
        "terms": profile.search.titles[:6],
        "location": profile.search.locations[0] if profile.search.locations else profile.search.country,
        "country": profile.search.country,
        "results_wanted": cfg.results_per_title,
        "hours_old": profile.search.max_age_days * 24,
        "is_remote": profile.search.remote == "remote_only",
    }
    try:
        proc = subprocess.run(
            [sys.executable, "-I", "-m", "jobpilot.sources.jobspy_worker"],
            input=json.dumps(req), capture_output=True, text=True, timeout=cfg.timeout_seconds,
        )
    except subprocess.TimeoutExpired as e:
        raise SourceError(f"JobSpy timed out after {cfg.timeout_seconds}s") from e
    if proc.returncode != 0:
        raise SourceError(f"JobSpy worker failed: {proc.stderr.strip()[-300:]}")
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError as e:
        raise SourceError(f"JobSpy returned non-JSON: {proc.stdout[:200]!r}") from e

    for site, err in data.get("errors", {}).items():
        log(f"    jobspy/{site}: {err}")

    out = []
    for r in data["jobs"]:
        title = r.get("title") or ""
        if not matches_any(title, profile.search.titles):
            continue  # search engines return loose matches
        loc = r.get("location") or ""
        url = r.get("job_url_direct") or r.get("job_url") or ""
        out.append(Job(
            url=url, title=title, company=r.get("company") or "", source=f"jobspy:{r.get('site')}",
            location=loc, remote=r.get("is_remote"),
            description=r.get("description") or "",
            salary_min=r.get("min_amount") if r.get("interval") in (None, "yearly") else None,
            salary_max=r.get("max_amount") if r.get("interval") in (None, "yearly") else None,
            currency=r.get("currency") or "",
            posted_at=r.get("date_posted"),
            apply_url=r.get("job_url_direct") or "",
            extra={"board_url": r.get("job_url")},
        ))
    sites_with_errors = set(data.get("errors", {}))
    if not out and sites_with_errors >= set(cfg.sites):
        raise SourceError("every JobSpy site failed: " + "; ".join(data["errors"].values()))
    return out
