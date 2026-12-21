"""Discovery: run every enabled source in parallel, each isolated (PLAN R1).

A source that raises, times out or returns garbage is logged in source_health and the
run continues with the others. 5 failures in a row → source paused for 7 days.
"""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Callable

from ..db import DB
from ..models import Job
from ..titles import title_ok
from . import apis, careerops, jobspy_src, yc

Fetcher = Callable[[object, Callable[[str], None]], list[Job]]


def enabled_sources(profile) -> dict[str, Fetcher]:
    s = profile.sources
    table: dict[str, tuple[bool, Fetcher]] = {
        "careerops": (s.careerops.enabled, careerops.fetch),
        "jobspy": (s.jobspy.enabled, jobspy_src.fetch),
        "remoteok": (s.remoteok, apis.remoteok),
        "remotive": (s.remotive, apis.remotive),
        "himalayas": (s.himalayas, apis.himalayas),
        "jobicy": (s.jobicy, apis.jobicy),
        "arbeitnow": (s.arbeitnow, apis.arbeitnow),
        "hn": (s.hn_whos_hiring, apis.hn_whos_hiring),
        "yc": (s.yc.enabled, yc.fetch),
    }
    return {name: fn for name, (on, fn) in table.items() if on}


def discover(profile, db: DB, log: Callable[[str], None] = print, only: list[str] | None = None) -> dict:
    sources = enabled_sources(profile)
    if only:
        sources = {k: v for k, v in sources.items() if k in only}
    stats: dict = {"sources": {}, "new": 0, "seen": 0, "dropped_title": 0}

    runnable = {}
    for name, fn in sources.items():
        if db.source_disabled(name) and not only:
            log(f"  ⏸  {name}: paused after repeated failures (see `jobpilot sources`)")
            stats["sources"][name] = {"status": "paused"}
        else:
            runnable[name] = fn

    def _run(name: str, fn: Fetcher):
        t0 = time.time()
        lines: list[str] = []
        jobs = fn(profile, lines.append)
        return jobs, lines, time.time() - t0

    with ThreadPoolExecutor(max_workers=max(1, len(runnable))) as ex:
        futs = {ex.submit(_run, n, f): n for n, f in runnable.items()}
        for fut in as_completed(futs):
            name = futs[fut]
            try:
                jobs, lines, secs = fut.result()
            except Exception as e:  # noqa: BLE001 — a source must never kill the run
                msg = f"{type(e).__name__}: {e}"
                db.source_failed(name, msg)
                stats["sources"][name] = {"status": "error", "error": msg[:300]}
                log(f"  ❌ {name}: {msg[:200]}")
                continue
            for line in lines:
                log(line)
            new = kept = 0
            for job in jobs:
                if not job.is_valid():
                    continue
                ok, _ = title_ok(job.title, profile.search.titles, profile.search.exclude_titles)
                if not ok:
                    stats["dropped_title"] += 1
                    continue
                _, is_new = db.upsert_job(job)
                kept += 1
                new += is_new
            db.source_ok(name, kept)
            stats["sources"][name] = {"status": "ok", "found": kept, "new": new, "seconds": round(secs, 1)}
            stats["new"] += new
            stats["seen"] += kept
            log(f"  ✅ {name}: {kept} matching jobs, {new} new ({secs:.0f}s)")
    return stats
