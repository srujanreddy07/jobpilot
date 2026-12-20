"""`jobpilot run` — the whole daily loop, safe to run unattended (PLAN phase 7).

scan → process → score → tailor → apply → notify, with:
  - a lock file so two runs never overlap (launchd + a manual run at the same time),
  - every stage isolated: one failing stage is logged and the rest still run,
  - a DB backup before anything changes,
  - a log file per run in ~/jobpilot-data/logs/,
  - one macOS notification summarising what needs you.
"""
from __future__ import annotations

import os
import subprocess
import sys
import traceback
from datetime import datetime
from pathlib import Path

from . import paths
from .config import load_profile
from .db import DB


class Lock:
    def __init__(self, path: Path):
        self.path = path

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            pid = (self.path.read_text().strip() or "0")
            if pid.isdigit() and _alive(int(pid)):
                raise RuntimeError(f"another JobPilot run is in progress (pid {pid})") from None
            self.path.replace(self.path.with_suffix(".stale"))   # crashed run left it; move, don't delete
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.write(fd, str(os.getpid()).encode())
        os.close(fd)
        return self

    def __exit__(self, *exc):
        try:
            self.path.replace(self.path.with_suffix(".done"))
        except FileNotFoundError:
            pass


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def notify(title: str, message: str) -> None:
    """macOS notification. Text goes through argv (never interpolated into AppleScript)."""
    if sys.platform != "darwin":
        return
    script = 'on run argv\ndisplay notification (item 2 of argv) with title (item 1 of argv)\nend run'
    try:
        subprocess.run(["osascript", "-e", script, title[:80], message[:240]], timeout=10,
                       capture_output=True, check=False)
    except (OSError, subprocess.TimeoutExpired):
        pass


def run(no_sweep: bool = False, skip: tuple[str, ...] = (), quiet: bool = False) -> dict:
    profile = load_profile()
    if no_sweep:
        profile.sources.careerops.full_sweep = False
    paths.ensure_dirs()
    logf = paths.logs_dir() / f"run-{datetime.now():%Y%m%d-%H%M%S}.log"
    fh = logf.open("a", encoding="utf-8")

    def log(msg: str) -> None:
        line = f"{datetime.now():%H:%M:%S} {msg}"
        fh.write(line + "\n")
        fh.flush()
        if not quiet:
            print(msg, flush=True)

    db = DB()
    stats: dict = {}
    errors: list[str] = []
    with Lock(paths.data_home() / "run.lock"):
        run_id = db.start_run()
        log(f"JobPilot run #{run_id} — log: {logf}")
        try:
            db.backup()
        except Exception as e:  # noqa: BLE001
            errors.append(f"backup: {e}")
            log(f"⚠️  backup failed: {e}")

        from .apply.runner import apply_jobs
        from .pipeline import process
        from .score import score_jobs
        from .sources import discover
        from .tailor import tailor_jobs
        from .llm import get_backend

        def inbox_stage():
            from .mail.inbox import sync
            return sync(db, profile, log, backend=get_backend(profile.ai))

        def outreach_stage():
            from .mail.outreach import run_outreach
            return run_outreach(db, profile, get_backend(profile.ai), log)

        mail_on = profile.email.enabled
        stages = [
            ("inbox", inbox_stage if mail_on else lambda: {"skipped": "email not set up"}),
            ("scan", lambda: discover(profile, db, log)),
            ("process", lambda: process(db, profile, log)),
            ("score", lambda: score_jobs(db, profile, log)),
            ("tailor", lambda: tailor_jobs(db, profile, log)),
            ("apply", lambda: apply_jobs(db, profile, log) if profile.auto_apply.enabled else {"skipped": "disabled"}),
            ("outreach", outreach_stage if (mail_on and profile.outreach.enabled) else lambda: {"skipped": "off"}),
        ]
        for name, fn in stages:
            if name in skip:
                continue
            log(f"\n▶ {name}")
            try:
                stats[name] = fn()
                if isinstance(stats[name], dict) and stats[name].get("skipped") and len(stats[name]) == 1:
                    log(f"  skipped: {stats[name]['skipped']}")
            except Exception as e:  # noqa: BLE001 — isolate stages
                errors.append(f"{name}: {type(e).__name__}: {e}")
                log(f"❌ {name} failed: {type(e).__name__}: {e}")
                fh.write(traceback.format_exc())
        status = "ok" if not errors else "partial"
        db.finish_run(run_id, status, stats, "\n".join(errors))

    summary = summarize(db, profile)
    log("\n" + summary["text"])
    alerts = (stats.get("inbox") or {}).get("alerts") or []
    if alerts:   # someone wrote back — the most important news, always its own notification
        notify("📬 JobPilot: reply received", " · ".join(alerts[:4]))
    if profile.notify.macos and summary["notify"]:
        notify("JobPilot", summary["notify"])
    fh.close()
    return {"status": status, "stats": stats, "errors": errors, "log": str(logf)}


def summarize(db: DB, profile) -> dict:
    today = datetime.now().strftime("%Y-%m-%d")
    q = lambda sql, *a: db.conn.execute(sql, a).fetchone()[0]  # noqa: E731
    new_good = q("SELECT COUNT(*) FROM jobs WHERE score >= ? AND substr(updated_at,1,10)=? AND status IN ('scored','tailored')",
                 profile.notify.min_score, today)
    from .apply.runner import _SHORTENERS, posting_url
    ready_rows = db.jobs("status='tailored'")
    ready = len(ready_rows)
    from .apply.runner import generic_url
    manual = sum(1 for r in ready_rows if not posting_url(r) and not generic_url(r)
                 and not _SHORTENERS.match(r["apply_url"] or r["url"] or ""))
    needs = q("SELECT COUNT(*) FROM jobs WHERE status='needs_you'")
    from .apply.runner import open_question_keys
    live_keys = open_question_keys(db)
    waiting = sum(1 for (k,) in db.conn.execute("SELECT question_key FROM answers WHERE answer IS NULL") if k in live_keys)
    applied = q("SELECT COUNT(*) FROM applications WHERE result='submitted' AND substr(created_at,1,10)=?", today)
    shadowed = q("SELECT COUNT(*) FROM applications WHERE result='shadowed' AND substr(created_at,1,10)=?", today)
    parts = []
    if applied:
        parts.append(f"{applied} applied")
    if shadowed:
        parts.append(f"{shadowed} test-filled (check screenshots)")
    if new_good:
        parts.append(f"{new_good} strong match{'es' if new_good != 1 else ''} (≥{profile.notify.min_score})")
    if waiting:
        parts.append(f"{waiting} question{'s' if waiting != 1 else ''} need your answer")
    drafts = q("SELECT COUNT(*) FROM outreach WHERE status='draft'")
    if drafts:
        parts.append(f"{drafts} email draft{'s' if drafts != 1 else ''} to approve")
    if manual:
        parts.append(f"{manual} ready for you to apply (site not auto-fillable)")
    text = (f"Summary: {ready} ready to apply ({manual} on sites you apply to yourself, e.g. Workday) · {needs} need you · {waiting} open questions · "
            f"{applied} submitted today · {shadowed} test-filled today")
    return {"text": text, "notify": " · ".join(parts)}

