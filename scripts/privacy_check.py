#!/usr/bin/env python3
"""Fail if anything personal or secret would be published. Run before every push:

    python scripts/privacy_check.py

Checks every file git would publish (or every file in the repo, if git has no commits yet) for:
real-looking emails, non-555 phone numbers, home-directory paths, API keys/tokens, and personal
data files (profile.yml, resume.*, *.db, answers) that belong in ~/jobpilot-data instead.
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKIP_DIRS = {".git", ".venv", "venv", "__pycache__", ".pytest_cache", "node_modules", "build", "dist", ".eggs"}
SKIP_SUFFIX = {".png", ".jpg", ".jpeg", ".gif", ".ico", ".pdf", ".woff", ".woff2"}

EMAIL_OK = re.compile(r"(@(example\.(com|org|net)|anthropic\.com|users\.noreply\.github\.com)|\.(test|example|invalid))$", re.I)
RULES = [
    ("email", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
    ("phone", re.compile(r"(?<![\w./=#?&-])(?:\+?1[\s.-]?)?\(?([2-9]\d{2})\)?[\s.-]?(\d{3})[\s.-]?(\d{4})(?!\d)")),
    ("home path", re.compile(r"/(?:Users|home)/(?!runner\b|user\b|you\b|me\b|example\b|<)[A-Za-z0-9._-]+")),
    ("secret", re.compile(r"sk-ant-[A-Za-z0-9_-]{10,}|sk-[A-Za-z0-9]{32,}|gh[pousr]_[A-Za-z0-9]{30,}|"
                          r"AKIA[0-9A-Z]{16}|xox[abpr]-[A-Za-z0-9-]{10,}|-----BEGIN [A-Z ]*PRIVATE KEY-----")),
]
PERSONAL_FILES = re.compile(r"(^|/)(profile\.ya?ml|resume\.(md|pdf|docx)|answers\.ya?ml|\.env)$|\.db(-wal|-shm)?$")


def files() -> list[Path]:
    try:
        out = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard"], cwd=ROOT,
                             capture_output=True, text=True, check=True).stdout.split("\n")
        listed = [ROOT / f for f in out if f]
        if listed:
            return [p for p in listed if p.is_file()]
    except (OSError, subprocess.CalledProcessError):
        pass
    return [p for p in ROOT.rglob("*") if p.is_file() and not (set(p.relative_to(ROOT).parts) & SKIP_DIRS)]


def scan() -> list[str]:
    problems = []
    for p in files():
        rel = p.relative_to(ROOT).as_posix()
        if PERSONAL_FILES.search(rel) and "templates/" not in rel and "fixtures/" not in rel:
            problems.append(f"{rel}: personal data file — keep it in ~/jobpilot-data, not the repo")
            continue
        if p.suffix.lower() in SKIP_SUFFIX or p.stat().st_size > 2_000_000:
            continue
        try:
            text = p.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for n, line in enumerate(text.splitlines(), 1):
            if "privacy-ok" in line:        # explicit, reviewable opt-out for a line
                continue
            for name, rx in RULES:
                for m in rx.finditer(line):
                    hit = m.group(0)
                    if name == "email" and (EMAIL_OK.search(hit) or re.match(r"(no-?reply|do-?not-?reply)@", hit, re.I)):
                        continue
                    if name == "phone" and (m.group(2) == "555" or m.group(1) == "555"):
                        continue
                    problems.append(f"{rel}:{n}: possible {name}: {hit[:60]}")
    return problems


if __name__ == "__main__":
    found = scan()
    for f in found:
        print("✗", f)
    print(f"\n{'❌' if found else '✅'} privacy check: {len(found)} problem(s) in {len(files())} files")
    sys.exit(1 if found else 0)
