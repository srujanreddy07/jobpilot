"""Fact-guard (PLAN R11): a tailored resume may never claim anything the master resume doesn't.

Deterministic — plain code, not another AI call — so it can't be talked out of a violation.
Checks the tailored text against the master resume:
  1. numbers / metrics      ("70%", "1,200", "$2M", "3 years") must all appear in the master
  2. skills & tools         every recognized skill must appear in the master
  3. tech-looking names     ALLCAPS / MixedCase tokens ("NestJS", "GCP") must appear in the master
  4. job headings           every "### Title — Company" line must exist in the master
  5. dates                  every month/year date must exist in the master
  6. contact details        email/phone in the output must be the candidate's own
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .prescore import extract_skills

_NUM = re.compile(r"(?<![\w.])\$?\d[\d,]*(?:\.\d+)?\s*(?:%|k\b|K\b|M\b|B\b|x\b|\+)?")
_DATE = re.compile(r"\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?\s+\d{4}\b|\b(?:19|20)\d{2}\b", re.I)
_TECHNAME = re.compile(r"\b(?:[A-Z]{2,}[a-z]*|[A-Z][a-z]+[A-Z][A-Za-z]*|[a-z]+[A-Z][A-Za-z]*)\b")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
# Umbrella terms that are true when the resume shows one of these (kept narrow on purpose).
IMPLIED_BY = {
    "generative ai": (r"\bLLMs?\b", r"\bGPT-?\d", r"\bClaude\b"),
    "data pipelines": (r"\bpipelines?\b",),
    "llm": (r"\bLLMs?\b", r"\bClaude\b"),
    "ai agents": (r"\bagent(s|ic)?\b",),
}
_PHONE = re.compile(r"\+?\d[\d \t().-]{8,}\d")     # one line only: "10.0\n\n2020" is a GPA then a date
# Capitalized words that are just ordinary resume vocabulary, never claims.
_COMMON_CAPS = {"I", "A", "CV", "API", "APIs", "UI", "UX", "IT", "OK", "US", "USA", "B.S", "BS", "MS", "BA", "MBA",
                "PhD", "GPA", "CEO", "CTO", "SaaS", "PM", "QA", "HR", "KPI", "KPIs", "ROI", "LLC", "Inc", "Present"}


def _norm_num(s: str) -> str:
    s = s.strip().replace(",", "").replace("$", "").replace(" ", "").lower().rstrip("+")
    return s


def _numbers(text: str) -> set[str]:
    out = set()
    for m in _NUM.findall(text):
        n = _norm_num(m)
        if n and not re.fullmatch(r"[01]", n):       # "1 team", "0 incidents" are noise
            out.add(n)
    return out


def _headings(text: str) -> set[str]:
    """Role/school headings, compared up to the first " | " (GPA, tech list): dropping that tail is a
    harmless shortening; any invented number in it is still caught by the number check."""
    return {re.sub(r"\s+", " ", ln.lstrip("#").split(" | ")[0].strip().lower()) for ln in text.splitlines()
            if ln.strip().startswith("###")}


@dataclass
class FactReport:
    violations: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.violations

    def as_dict(self) -> dict:
        return {"ok": self.ok, "violations": self.violations}


def check_resume(tailored: str, master: str, email: str = "", phone: str = "") -> FactReport:
    r = FactReport()
    master_l = master.lower()

    master_nums = _numbers(master)
    for n in sorted(_numbers(tailored) - master_nums):
        r.violations.append(f"number not in your resume: {n}")

    for s in sorted(extract_skills(tailored) - extract_skills(master)):
        if any(re.search(pat, master, re.I) for pat in IMPLIED_BY.get(s, ())):
            continue          # a fair umbrella term for what the resume already shows
        r.violations.append(f"skill not in your resume: {s}")

    for tok in sorted(set(_TECHNAME.findall(tailored))):
        if tok in _COMMON_CAPS or tok.lower() in master_l:
            continue
        r.violations.append(f"name/tool not in your resume: {tok}")

    for h in sorted(_headings(tailored) - _headings(master)):
        r.violations.append(f"job heading changed or invented: '{h}'")

    master_dates = {d.lower().replace(".", "") for d in _DATE.findall(master)}
    for d in sorted({d.lower().replace(".", "") for d in _DATE.findall(tailored)} - master_dates):
        r.violations.append(f"date not in your resume: {d}")

    for e in set(_EMAIL.findall(tailored)):
        if e.lower() != email.lower():
            r.violations.append(f"unknown email address: {e}")
    digits = re.sub(r"\D", "", phone)[-10:]
    for p in set(_PHONE.findall(tailored)):
        pd = re.sub(r"\D", "", p)
        if len(pd) < 10:
            continue          # too few digits to be a phone number (e.g. "8.97 / 10.0")
        if digits and pd[-10:] != digits and not re.fullmatch(r"(19|20)\d{2}\s*[-–]\s*(19|20)\d{2}", p.strip()):
            r.violations.append(f"unknown phone number: {p.strip()}")
    return r


def check_cover_letter(letter: str, master: str, job_text: str) -> FactReport:
    """A cover letter may mention the employer's facts (from the posting), but any number it
    claims must come from the resume or the posting, and experience claims must use resume skills
    — tools named in the posting are allowed (the letter talks about the job)."""
    r = FactReport()
    allowed_nums = _numbers(master) | _numbers(job_text)
    for n in sorted(_numbers(letter) - allowed_nums):
        r.violations.append(f"number not in your resume or the posting: {n}")
    allowed_skills = extract_skills(master) | extract_skills(job_text)
    for s in sorted(extract_skills(letter) - allowed_skills):
        r.violations.append(f"skill not in your resume or the posting: {s}")
    return r
