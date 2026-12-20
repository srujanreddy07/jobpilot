"""Daily schedule via macOS launchd (PLAN phase 7).

launchd starts jobs with a bare PATH (/usr/bin:/bin...), so `node` and `claude` would be missing.
We record the directories they live in *now* and put them in the job's PATH.
If the Mac is asleep at the scheduled time, launchd runs the job when it wakes.
"""
from __future__ import annotations

import os
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

from . import paths

LABEL = "com.jobpilot.daily"


def plist_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def build_plist(hour: int, minute: int, also_at: list[str] | None = None) -> dict:
    dirs = []
    for tool in ("node", "claude", "ollama"):
        w = shutil.which(tool)
        if w and str(Path(w).parent) not in dirs:
            dirs.append(str(Path(w).parent))
    dirs += [str(Path(sys.executable).parent), "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin"]
    env = {"PATH": ":".join(dict.fromkeys(dirs)), "LANG": "en_US.UTF-8"}
    if os.environ.get("JOBPILOT_HOME"):
        env["JOBPILOT_HOME"] = os.environ["JOBPILOT_HOME"]
    logs = paths.logs_dir()
    return {
        "Label": LABEL,
        "ProgramArguments": [sys.executable, "-m", "jobpilot.cli", "run", "--quiet"],
        "StartCalendarInterval": [{"Hour": hour, "Minute": minute}] + [
            {"Hour": int(t.split(":")[0]), "Minute": int(t.split(":")[1])} for t in (also_at or [])],
        "EnvironmentVariables": env,
        "WorkingDirectory": str(paths.data_home()),
        "StandardOutPath": str(logs / "launchd.out.log"),
        "StandardErrorPath": str(logs / "launchd.err.log"),
        "ProcessType": "Background",
        "LowPriorityIO": True,
    }


def _launchctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["launchctl", *args], capture_output=True, text=True, timeout=30, check=False)


def install(time_hhmm: str, also_at: list[str] | None = None) -> str:
    if sys.platform != "darwin":
        raise RuntimeError("scheduling uses macOS launchd; on Linux use cron: `jobpilot run --quiet`")
    hour, minute = (int(x) for x in time_hhmm.split(":"))
    paths.ensure_dirs()
    p = plist_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    domain = f"gui/{os.getuid()}"
    if p.exists():
        _launchctl("bootout", domain, str(p))
    with p.open("wb") as fh:
        plistlib.dump(build_plist(hour, minute, also_at), fh)
    r = _launchctl("bootstrap", domain, str(p))
    if r.returncode != 0:
        raise RuntimeError(f"launchctl bootstrap failed: {r.stderr.strip() or r.stdout.strip()}")
    extra = f" + quick runs at {', '.join(also_at)}" if also_at else ""
    return f"Scheduled daily at {hour:02d}:{minute:02d}{extra} ({p})"


def uninstall() -> str:
    p = plist_path()
    if not p.exists():
        return "No schedule installed."
    _launchctl("bootout", f"gui/{os.getuid()}", str(p))
    dest = paths.data_home() / f"{LABEL}.plist.removed"
    shutil.move(str(p), dest)   # keep a copy instead of deleting
    return f"Schedule removed (old file kept at {dest})."


def status() -> str:
    p = plist_path()
    if not p.exists():
        return "Not scheduled. Run `jobpilot schedule on`."
    with p.open("rb") as fh:
        d = plistlib.load(fh)
    t = d.get("StartCalendarInterval", {})
    times = t if isinstance(t, list) else [t]
    t = times[0] if times else {}
    loaded = _launchctl("print", f"gui/{os.getuid()}/{LABEL}").returncode == 0
    when = ", ".join(f"{x.get('Hour', 0):02d}:{x.get('Minute', 0):02d}" for x in times)
    return (f"Scheduled daily at {when} — "
            f"{'loaded' if loaded else 'NOT loaded (run `jobpilot schedule on` again)'}\n"
            f"Python: {d['ProgramArguments'][0]}")
