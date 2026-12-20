"""Title keyword matching, shared by every source.

Same rules as career-ops so one profile means the same thing everywhere:
  - plain keyword: case-insensitive substring ("Backend" matches "Backend Engineer")
  - 2–3 letter keyword ("AI", "ML", "SRE"): whole word only (AI ≠ "mAIntenance")
  - "word:Intern": whole word only (rejects "Intern", keeps "Internal Tools")
Matching ignores punctuation/hyphens: "Full-Stack" == "Full Stack" == "fullstack" handled
by also comparing a space-free form.
"""
from __future__ import annotations

import re
from functools import lru_cache


def _norm(s: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9+#]+", " ", (s or "").lower()).split())


@lru_cache(maxsize=4096)
def _compile(kw: str):
    whole = False
    if kw.lower().startswith("word:"):
        kw, whole = kw[5:], True
    n = _norm(kw)
    if not n:
        return None
    if whole or len(n.replace(" ", "")) <= 3:
        rx = re.compile(r"(?<![a-z0-9])" + re.escape(n) + r"(?![a-z0-9])")
        return lambda t, ts: bool(rx.search(t))
    squashed = n.replace(" ", "")
    return lambda t, ts: n in t or squashed in ts


def matches_any(title: str, keywords: list[str]) -> str | None:
    """Return the first keyword that matches, or None."""
    t = _norm(title)
    ts = t.replace(" ", "")
    for kw in keywords:
        f = _compile(kw)
        if f and f(t, ts):
            return kw
    return None


def title_ok(title: str, positive: list[str], negative: list[str]) -> tuple[bool, str]:
    if not matches_any(title, positive):
        return False, "title not in target roles"
    bad = matches_any(title, negative)
    if bad:
        return False, f"title excluded by '{bad}'"
    return True, ""
