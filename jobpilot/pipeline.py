"""Pipeline stages. Each stage is idempotent and only touches rows in the state it owns,
so a crashed or interrupted run simply resumes on the next run."""
from __future__ import annotations

import json
from typing import Callable

from . import filters, jd
from .db import DB
from .prescore import candidate_skills, prescore

Log = Callable[[str], None]


def stage_filter(db: DB, profile, log: Log = print) -> dict:
    rows = db.jobs("status='new'")
    dropped: dict[str, int] = {}
    with db.tx():
        for r in rows:
            ok, why = filters.check(r, profile)
            if not ok:
                db.update_job(r["id"], status="filtered", filter_reason=why)
                key = "too old" if why.startswith("posted ") else why.split(":")[0][:40]
                dropped[key] = dropped.get(key, 0) + 1
    kept = len(rows) - sum(dropped.values())
    log(f"  filters: {kept} kept, {sum(dropped.values())} filtered {dropped if dropped else ''}")
    return {"kept": kept, "filtered": dropped}


def stage_jd(db: DB, profile, log: Log = print, limit: int = 200) -> dict:
    rows = db.jobs("status='new' AND jd_status='none'", order="first_seen DESC", limit=limit)
    if not rows:
        return {"fetched": 0}
    co = profile.sources.careerops.resolved_path() if profile.sources.careerops.enabled else None
    urls = {r["id"]: (r["apply_url"] if r["ats"] in ("greenhouse", "lever", "ashby") and r["apply_url"] else r["url"])
            for r in rows}
    results = jd.fetch_many(list(set(urls.values())), co)
    counts = {"ok": 0, "closed": 0, "failed": 0}
    with db.tx():
        for jid, url in urls.items():
            res = results[url]
            counts[res.status] += 1
            if res.status == "ok":
                db.update_job(jid, description=res.text, jd_status="ok", jd_detail="")
            elif res.status == "closed":
                db.update_job(jid, jd_status="closed", status="closed", jd_detail=res.detail,
                              filter_reason="posting closed")
            else:
                db.update_job(jid, jd_status="failed", jd_detail=res.detail)
    log(f"  descriptions: {counts['ok']} fetched, {counts['closed']} closed postings, {counts['failed']} unavailable")
    return counts


def stage_prescore(db: DB, profile, log: Log = print) -> dict:
    resume_path = profile.candidate.resume_path()
    resume = resume_path.read_text(encoding="utf-8", errors="replace") if resume_path.exists() else ""
    skills = candidate_skills(profile, resume)
    rows = db.jobs("status='new'")
    with db.tx():
        for r in rows:
            s, detail = prescore(r, profile, skills)
            db.update_job(r["id"], prescore=s, prescore_json=json.dumps(detail))
    log(f"  pre-score: {len(rows)} jobs ranked locally ({len(skills)} skills from your resume/profile)")
    return {"prescored": len(rows)}


def process(db: DB, profile, log: Log = print) -> dict:
    """filter → descriptions → filter again (sponsorship needs the JD) → pre-score."""
    out = {"filter": stage_filter(db, profile, log)}
    out["jd"] = stage_jd(db, profile, log)
    out["filter2"] = stage_filter(db, profile, lambda m: log(m.replace("filters:", "filters (after descriptions):")))
    out["prescore"] = stage_prescore(db, profile, log)
    return out
