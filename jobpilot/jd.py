"""Job-description fetch + liveness (PLAN R3).

1. career-ops `fetch-jd.mjs <url>`: ATS public APIs (Greenhouse, Lever, Ashby, Workday,
   SmartRecruiters, Workable, ...) + schema.org JSON-LD. Exit 0 = text, 3 = CLOSED, 1 = miss.
2. Fallback: our own JSON-LD JobPosting parse.
Known-blocked hosts (Glassdoor 403, LinkedIn 429) are not attempted.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import requests
from bs4 import BeautifulSoup

from . import paths
from .sources._http import UA, html_to_text

BLOCKED_HOSTS = ("glassdoor.", "linkedin.com", "ziprecruiter.")
MIN_JD_CHARS = 200


@dataclass
class JDResult:
    status: str          # ok | closed | failed
    text: str = ""
    detail: str = ""


def _careerops(url: str, co_path, timeout: int = 60) -> JDResult | None:
    if not co_path or not (co_path / "fetch-jd.mjs").exists():
        return None
    import os
    env = dict(os.environ, CAREER_OPS_ROOT=str(paths.careerops_data_root()), NO_COLOR="1")
    try:
        p = subprocess.run([shutil.which("node") or "node", "fetch-jd.mjs", url], cwd=co_path, env=env,
                           capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return None
    if p.returncode == 0 and len(p.stdout.strip()) >= MIN_JD_CHARS:
        return JDResult("ok", p.stdout.strip())
    if p.returncode == 3:
        return JDResult("closed", detail=p.stdout.strip()[:200])
    return None


def _jsonld(url: str) -> JDResult | None:
    try:
        r = requests.get(url, headers={"User-Agent": UA}, timeout=(10, 30))
    except requests.RequestException as e:
        return JDResult("failed", detail=str(e)[:200])
    if r.status_code in (404, 410):
        return JDResult("closed", detail=f"HTTP {r.status_code}")
    if r.status_code >= 400:
        return JDResult("failed", detail=f"HTTP {r.status_code}")
    soup = BeautifulSoup(r.text, "html.parser")
    for tag in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(tag.string or "")
        except (json.JSONDecodeError, TypeError):
            continue
        items = data if isinstance(data, list) else data.get("@graph", [data]) if isinstance(data, dict) else []
        for it in items:
            if isinstance(it, dict) and it.get("@type") == "JobPosting" and it.get("description"):
                text = html_to_text(it["description"])
                if len(text) >= MIN_JD_CHARS:
                    return JDResult("ok", text)
    return None


def fetch_one(url: str, co_path=None) -> JDResult:
    if any(h in url for h in BLOCKED_HOSTS):
        return JDResult("failed", detail="host blocks automated access")
    res = _careerops(url, co_path)
    if res:
        return res
    res = _jsonld(url)
    return res or JDResult("failed", detail="no description found")


def fetch_many(urls: list[str], co_path=None, workers: int = 6) -> dict[str, JDResult]:
    with ThreadPoolExecutor(max_workers=workers) as ex:
        return dict(zip(urls, ex.map(lambda u: fetch_one(u, co_path), urls)))


# ---------------------------------------------------------------- token diet

import re as _re

_BOILER_HEAD = _re.compile(
    r"^\W*(equal (employment )?opportunit|eeo\b|e-verify|accommodation|reasonable accommodation|"
    r"(our |the )?benefits|perks|what we offer|why (join|work)|about (us|the company|[A-Z][\w&.\- ]{1,40})$|"
    r"who we are|our (mission|values|culture|story)|life at|privacy (notice|policy)|pay transparency|"
    r"applicant privacy|california (consumer|applicants)|know your rights|recruitment fraud|beware of)", _re.I)
_KEEP_HEAD = _re.compile(r"^\W*(about (the )?(role|job|position|team)|responsib|requirement|qualif|what you|you will|"
                         r"you have|you.ll|must have|nice to have|preferred|skills|experience|the role|your role|"
                         r"compensation|salary|pay range|location|tech stack)", _re.I)
_BOILER_LINE = _re.compile(r"equal opportunity employer|without regard to (race|age)|protected veteran|"
                           r"sexual orientation|gender identity|national origin|genetic information|e-verify|"
                           r"reasonable accommodation|401\(?k\)?|dental|vision insurance|paid time off|"
                           r"parental leave|wellness (stipend|benefit)|commuter benefit|fair chance", _re.I)


def condense(text: str, max_chars: int = 8_000) -> tuple[str, bool]:
    """Drop sections and lines that never change a fit judgement (EEO statements, benefits,
    company marketing, privacy notices), then cap length. Lines with $ amounts are always kept."""
    if not text:
        return "", False
    out, skipping, removed = [], False, False
    for line in text.splitlines():
        s = line.strip()
        short = 0 < len(s) <= 60 and not s.endswith(".")
        if short and _KEEP_HEAD.search(s):
            skipping = False
        elif short and _BOILER_HEAD.search(s):
            skipping, removed = True, True
            continue
        if "$" in s:
            out.append(line)
            continue
        if skipping or _BOILER_LINE.search(s):
            removed = True
            continue
        out.append(line)
    res = _re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()
    if len(res) < 0.25 * len(text.strip()) and len(text) > 1500:
        res, removed = text.strip(), False          # heuristic misfired: keep the original
    if len(res) > max_chars:
        res, removed = res[:max_chars] + "\n[…shortened]", True
    return res, removed
