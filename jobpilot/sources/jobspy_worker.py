"""Runs JobSpy in its own process (PLAN R1, R20).

A scraper can hang on a socket or crash inside pandas; a thread can't be killed but a
process can. Reads a JSON request on stdin, writes a JSON list of jobs on stdout.
Each site is scraped separately so one blocked site (LinkedIn 429) doesn't lose the rest.
"""
from __future__ import annotations

import json
import math
import sys
import warnings


def _clean(v):
    if v is None:
        return None
    if isinstance(v, float) and math.isnan(v):
        return None
    if hasattr(v, "isoformat"):
        return v.isoformat()[:10]
    return v


def main() -> int:
    warnings.filterwarnings("ignore")
    req = json.load(sys.stdin)
    from jobspy import scrape_jobs  # imported late: heavy (pandas)

    results, errors = [], {}
    for site in req["sites"]:
        for term in req["terms"]:
            try:
                df = scrape_jobs(
                    site_name=[site],
                    search_term=term,
                    google_search_term=f"{term} jobs in {req['location']} since yesterday",
                    location=req["location"],
                    results_wanted=req["results_wanted"],
                    hours_old=req["hours_old"],
                    country_indeed=req["country"],
                    is_remote=req.get("is_remote", False),
                    linkedin_fetch_description=False,
                    description_format="markdown",
                    verbose=0,
                )
            except Exception as e:  # noqa: BLE001 — report, keep going
                errors.setdefault(site, f"{type(e).__name__}: {str(e)[:200]}")
                continue
            for rec in df.to_dict("records"):
                results.append({k: _clean(v) for k, v in rec.items()})
    json.dump({"jobs": results, "errors": errors}, sys.stdout, default=str)
    return 0


if __name__ == "__main__":
    sys.exit(main())
