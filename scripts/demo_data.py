#!/usr/bin/env python3
"""Build a demo data folder with fictional jobs, for screenshots and trying the dashboard.

    python scripts/demo_data.py /tmp/jobpilot-demo
    JOBPILOT_HOME=/tmp/jobpilot-demo jobpilot dashboard

Every company, job and score here is made up. Nothing is fetched and no AI is called.
"""
from __future__ import annotations

import json
import shutil
import sys
from datetime import date, timedelta
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

# (company, title, location, ats, score, verdict, strengths, gaps, red_flags, status)
JOBS = [
    ("Northwind Labs", "Applied AI Engineer, New Grad", "San Francisco, CA", "ashby", 88, "strong",
     ["Built LLM agents with guardrails and evals", "Python + RAG match the core stack", "New-grad friendly"],
     ["No production Kubernetes experience"], [], "tailored"),
    ("Bluefin Health", "Machine Learning Engineer I", "Boston, MA", "greenhouse", 82, "strong",
     ["PyTorch and fine-tuning (LoRA) experience", "Data-cleaning research fits their data team"],
     ["No healthcare domain experience"], [], "tailored"),
    ("Cobalt Analytics", "Data Scientist, LLM Evaluation", "New York, NY", "lever", 79, "good",
     ["LLM evaluation with precision/recall/F1", "SQL and pandas"], ["Asks for A/B testing experience"], [],
     "tailored"),
    ("Harbor Robotics", "Software Engineer, AI Platform", "Remote (US)", "greenhouse", 74, "good",
     ["Python services and Playwright automation", "Cost-aware LLM usage"], ["Go is preferred"], [], "scored"),
    ("Juniper Finance", "AI Developer", "Charlotte, NC", "ashby", 71, "good",
     ["Prompt engineering and structured output"], ["Finance domain is new", "Java listed as primary"], [],
     "scored"),
    ("Maple Logistics", "Junior Data Engineer", "Chicago, IL", "workday", 64, "fair",
     ["SQL, pandas, DuckDB"], ["Airflow and dbt required", "No cloud certification"], [], "scored"),
    ("Orbit Defense", "Software Engineer II", "Huntsville, AL", "greenhouse", 25, "poor",
     ["Python"], ["3+ years required"], ["Requires US citizenship (ITAR)"], "scored"),
]


def main(target: str) -> None:
    home = Path(target).expanduser().resolve()
    if home.exists():
        shutil.rmtree(home)
    home.mkdir(parents=True)
    import os
    os.environ["JOBPILOT_HOME"] = str(home)

    shutil.copy(REPO / "jobpilot/templates/profile.example.yml", home / "profile.yml")
    shutil.copy(REPO / "jobpilot/templates/resume.example.md", home / "resume.md")

    from jobpilot.db import DB, now
    from jobpilot.models import Job

    db = DB()
    today = date.today()
    for i, (company, title, loc, ats, score, verdict, strengths, gaps, flags, status) in enumerate(JOBS):
        slug = company.lower().replace(" ", "")
        url = {"ashby": f"https://jobs.ashbyhq.com/{slug}/{i}",
               "greenhouse": f"https://boards.greenhouse.io/{slug}/jobs/{1000 + i}",
               "lever": f"https://jobs.lever.co/{slug}/{i}",
               "workday": f"https://{slug}.wd1.myworkdayjobs.com/careers/job/{i}"}[ats]
        job = Job(url=url, title=title, company=company, source="careerops", location=loc,
                  posted_at=(today - timedelta(days=i % 4)).isoformat(),
                  description=f"{company} is hiring: {title}. (Demo posting; company and role are fictional.)",
                  salary_min=95000 + 5000 * (len(JOBS) - i), salary_max=130000 + 5000 * (len(JOBS) - i),
                  currency="USD")
        job_id, _ = db.upsert_job(job)
        card = {"score": score, "verdict": verdict, "skills_match": round(score / 10),
                "seniority_match": 8, "location_match": 10, "domain_match": round(score / 11),
                "years_required": None, "sponsorship": "not_mentioned", "strengths": strengths,
                "gaps": gaps, "red_flags": flags,
                "summary": f"Demo: {verdict} fit for {title} at {company}."}
        db.update_job(job_id, status=status, score=score, score_json=json.dumps(card),
                      score_meta=json.dumps({"model": "demo", "prompt": "score-v3"}),
                      scored_at=now(), prescore=round(score / 100, 2))

    for kind, inp, out, cost in [("score", 2100, 260, 0.019)] * 7 + [("tailor", 5200, 1900, 0.06)] * 3:
        db.record_llm(kind, {"model": "demo", "input": inp, "output": out, "cache_read": 0,
                             "cache_write": 0, "cost_usd": cost})
    for src, n in [("careerops", 412), ("remoteok", 38), ("remotive", 21), ("himalayas", 17),
                   ("jobicy", 9), ("hn", 14), ("jobspy", 55)]:
        db.source_ok(src, n)
    print(f"demo data written to {home}\nnext: JOBPILOT_HOME={home} jobpilot dashboard")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "/tmp/jobpilot-demo")
