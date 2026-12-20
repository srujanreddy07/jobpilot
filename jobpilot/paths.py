"""Where JobPilot keeps things.

User data lives OUTSIDE the git repo (default ~/jobpilot-data) so it can never be
pushed to GitHub by accident. Override with the JOBPILOT_HOME env var.
"""
from __future__ import annotations

import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def data_home() -> Path:
    env = os.environ.get("JOBPILOT_HOME", "").strip()
    return Path(env).expanduser().resolve() if env else Path.home() / "jobpilot-data"


def profile_path() -> Path:
    return data_home() / "profile.yml"


def db_path() -> Path:
    return data_home() / "jobpilot.db"


def out_dir() -> Path:
    return data_home() / "out"


def logs_dir() -> Path:
    return data_home() / "logs"


def backups_dir() -> Path:
    return data_home() / "backups"


def careerops_data_root() -> Path:
    """Isolated data root handed to career-ops (PLAN R5): its scan-history
    dedups URLs forever, so it must never share state with anything else."""
    return data_home() / "careerops-data"


def ensure_dirs() -> None:
    for d in (data_home(), out_dir(), logs_dir(), backups_dir(), careerops_data_root()):
        d.mkdir(parents=True, exist_ok=True)
