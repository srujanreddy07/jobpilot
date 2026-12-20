"""ATS checks for a generated resume (ideas from Resume-Matcher and JadeAI; own implementation).

1. read_back(): read the PDF's text the way an ATS parser does (plain text extraction, no
   layout) and confirm nothing was lost: name, email, phone, every section and role heading,
   in order, and ~all of the words.
2. keyword_coverage(): which skills the posting asks for are
     - covered    : in the tailored resume,
     - unused     : in your master resume but left out of this version (safe to add back),
     - missing    : not in your master resume at all (a real gap: never added by JobPilot).
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .prescore import extract_skills

MIN_WORD_COVERAGE = 0.97


@dataclass
class ReadBack:
    ok: bool
    problems: list[str] = field(default_factory=list)
    word_coverage: float = 0.0
    chars: int = 0

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class Coverage:
    covered: list[str]
    unused: list[str]
    missing: list[str]

    @property
    def score(self) -> float:
        """Share of the posting's skills the tailored resume shows (0-1); 1.0 if the posting names none."""
        asked = len(self.covered) + len(self.unused) + len(self.missing)
        return len(self.covered) / asked if asked else 1.0

    def as_dict(self) -> dict:
        return {**asdict(self), "score": round(self.score, 3)}


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKC", s or "")          # ligatures (ﬁ -> fi), full-width chars
    s = s.replace("\u00ad", "")                          # soft hyphens
    s = re.sub(r"[‐‑‒–—−]", "-", s)
    return re.sub(r"\s+", " ", s).strip().lower()


def _words(s: str) -> list[str]:
    return re.findall(r"[a-z0-9][a-z0-9+#.%$/-]*", _norm(s))


def _md_plain(md: str) -> str:
    md = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", md)
    return re.sub(r"[*_`#>]", " ", md)


def pdf_text(pdf: Path) -> str:
    from pypdf import PdfReader
    return "\n".join((p.extract_text() or "") for p in PdfReader(str(pdf)).pages)


def read_back(pdf: Path, md: str, email: str = "", phone: str = "") -> ReadBack:
    try:
        text = pdf_text(pdf)
    except Exception as e:  # noqa: BLE001 - an unreadable PDF is exactly what we want to report
        return ReadBack(False, [f"PDF could not be read as text: {type(e).__name__}"])
    flat = _norm(text)
    squashed = flat.replace(" ", "")
    problems = []
    if len(flat) < 200:
        problems.append("almost no text could be extracted (image-only or broken PDF?)")
    name = next((l[2:].strip() for l in md.splitlines() if l.startswith("# ")), "")
    for label, value in (("name", name), ("email", email)):
        if value and _norm(value).replace(" ", "") not in squashed:
            problems.append(f"{label} not found in the extracted text")
    # Phones are compared by digits: "555-010-1234" in the PDF matches "+1 555 010 1234" in the profile.
    digits = re.sub(r"\D", "", phone or "")[-10:]
    if digits and digits not in re.sub(r"\D", "", text):
        problems.append("phone not found in the extracted text")
    # Section and role headings must all be present, in the same order.
    heads = [re.sub(r"\s+", " ", l.lstrip("#").strip()) for l in md.splitlines() if re.match(r"^#{2,3} ", l)]
    pos = 0
    for h in heads:
        key = _norm(_md_plain(h)).replace(" ", "")
        at = squashed.find(key, pos)
        if at < 0:
            problems.append(f"heading missing or out of order: {h[:60]}")
        else:
            pos = at
    md_words = _words(_md_plain(md))
    have = set(_words(text))
    cov = sum(w in have or w.replace("-", "") in squashed for w in md_words) / max(1, len(md_words))
    if cov < MIN_WORD_COVERAGE:
        problems.append(f"only {cov:.0%} of the resume's words were read back (expected {MIN_WORD_COVERAGE:.0%}+)")
    return ReadBack(not problems, problems, round(cov, 4), len(flat))


def keyword_coverage(job_text: str, tailored_md: str, master_md: str) -> Coverage:
    asked = extract_skills(job_text)
    in_tailored = extract_skills(tailored_md)
    in_master = extract_skills(master_md)
    return Coverage(covered=sorted(asked & in_tailored),
                    unused=sorted((asked & in_master) - in_tailored),
                    missing=sorted(asked - in_master - in_tailored))
