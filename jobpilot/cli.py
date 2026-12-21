"""JobPilot command line."""
from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
from importlib import resources
from pathlib import Path

from . import __version__, paths
from .config import ConfigError, load_profile


def _tpl(name: str) -> str:
    return resources.files("jobpilot").joinpath("templates", name).read_text(encoding="utf-8")


# ---------------------------------------------------------------- init

def cmd_init(args: argparse.Namespace) -> int:
    paths.ensure_dirs()
    created = []
    for name, dest in (("profile.example.yml", paths.profile_path()),
                       ("resume.example.md", paths.data_home() / "resume.md")):
        if dest.exists() and not args.force:
            print(f"  exists, kept: {dest}")
            continue
        dest.write_text(_tpl(name), encoding="utf-8")
        created.append(dest)
        print(f"  created: {dest}")
    print("\nNext:\n  1. Edit your profile:  open", paths.profile_path(),
          "\n  2. Replace resume.md with your real resume (Markdown)"
          "\n  3. Check everything:   jobpilot doctor")
    return 0


# ---------------------------------------------------------------- doctor

class _Report:
    def __init__(self) -> None:
        self.fails = 0
        self.warns = 0

    def ok(self, msg: str) -> None:
        print(f"  ✅ {msg}")

    def warn(self, msg: str) -> None:
        self.warns += 1
        print(f"  ⚠️  {msg}")

    def fail(self, msg: str) -> None:
        self.fails += 1
        print(f"  ❌ {msg}")


def cmd_doctor(args: argparse.Namespace) -> int:
    r = _Report()
    print(f"JobPilot {__version__} — doctor\n")

    v = sys.version_info
    (r.ok if (3, 11) <= v[:2] < (3, 14) else r.fail)(f"Python {v.major}.{v.minor}.{v.micro}")

    home = paths.data_home()
    try:
        home.relative_to(paths.REPO_ROOT)
        r.fail(f"Data dir {home} is inside the git repo — personal data could be pushed to GitHub")
    except ValueError:
        r.ok(f"Data dir {home} (outside the repo)")

    profile = None
    try:
        profile = load_profile()
        r.ok(f"Profile valid: {len(profile.search.titles)} target titles")
    except ConfigError as e:
        r.fail(str(e))

    if profile:
        rp = profile.candidate.resume_path()
        if not rp.exists():
            r.fail(f"Resume not found: {rp}")
        else:
            text = rp.read_text(encoding="utf-8", errors="replace")
            if "Alex Example" in text:
                r.warn("resume.md is still the SAMPLE resume — replace it with yours")
            elif len(text) < 500:
                r.warn(f"Resume looks very short ({len(text)} chars)")
            else:
                r.ok(f"Resume: {rp.name} ({len(text)} chars)")
        if profile.candidate.email.endswith("@example.com"):
            r.warn("Profile still has the example email/name — edit candidate: in profile.yml")

        co = profile.sources.careerops
        if co.enabled:
            p = co.resolved_path()
            if not (p / "scan.mjs").exists():
                r.fail(f"career-ops not found at {p} (git clone https://github.com/career-ops-hq/career-ops)")
            elif not (p / "node_modules").exists():
                r.fail(f"career-ops dependencies missing: cd {p} && npm install")
            else:
                head = subprocess.run(["git", "-C", str(p), "rev-parse", "--short", "HEAD"],
                                      capture_output=True, text=True).stdout.strip()
                r.ok(f"career-ops at {p} ({head or 'unknown commit'})")
            if not shutil.which("node"):
                r.fail("node not found (brew install node)")

        if profile.ai.backend == "claude_cli":
            (r.ok if shutil.which("claude") else r.fail)("claude CLI " + ("found" if shutil.which("claude") else "not found"))
        elif profile.ai.backend == "ollama":
            (r.ok if shutil.which("ollama") else r.fail)("ollama " + ("found" if shutil.which("ollama") else "not found"))
        elif profile.ai.backend == "anthropic_api":
            import os
            (r.ok if os.environ.get("ANTHROPIC_API_KEY") else r.fail)("ANTHROPIC_API_KEY set")
        else:
            r.warn("AI backend is 'none': jobs are ranked by keyword pre-score only")

        if profile.auto_apply.enabled:
            msg = f"Auto-apply ON, mode={profile.auto_apply.mode}, min score {profile.auto_apply.min_score}, cap {profile.auto_apply.daily_cap}/day"
            r.ok(msg) if profile.auto_apply.mode == "shadow" else r.warn(msg + " (really submits)")

        if profile.email.enabled:
            from .mail.account import Account, MailError
            try:
                acct = Account.from_profile(profile)
                acct.password()
                r.ok(f"Mailbox {acct.address}: password in Keychain (run `jobpilot email test` to try the login)")
            except MailError as e:
                r.fail(f"Email: {e}")
            if profile.outreach.enabled:
                msg = (f"Outreach ON, mode={profile.outreach.mode}, cap {profile.outreach.daily_cap}/day, "
                       f"min score {profile.outreach.min_score}")
                r.ok(msg) if profile.outreach.mode == "draft" else r.warn(msg + " (sends without asking)")
        else:
            r.warn("Email not connected: replies won't update statuses and outreach is off (`jobpilot email setup`)")

    try:
        from .db import DB
        db = DB()
        n = db.conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
        db.close()
        r.ok(f"Database OK ({n} jobs)")
    except Exception as e:  # noqa: BLE001
        r.fail(f"Database: {e}")

    pw_cache = Path.home() / "Library/Caches/ms-playwright"
    (r.ok if pw_cache.exists() and any(pw_cache.glob("chromium*")) else r.warn)(
        "Playwright Chromium " + ("installed" if pw_cache.exists() else "missing (run: .venv/bin/playwright install chromium)"))

    free_gb = shutil.disk_usage(home if home.exists() else Path.home()).free / 1e9
    (r.ok if free_gb > 2 else r.warn)(f"Disk free: {free_gb:.1f} GB")

    print(f"\n{r.fails} problem(s), {r.warns} warning(s)")
    return 1 if r.fails else 0


# ---------------------------------------------------------------- scan / sources / list

def cmd_scan(args: argparse.Namespace) -> int:
    from .db import DB
    from .sources import discover
    profile = load_profile()
    if args.no_sweep:
        profile.sources.careerops.full_sweep = False
    paths.ensure_dirs()
    db = DB()
    print("Discovering jobs…")
    stats = discover(profile, db, only=args.only)
    print(f"\n{stats['seen']} matching jobs seen, {stats['new']} new. Total in DB: "
          f"{db.conn.execute('SELECT COUNT(*) FROM jobs').fetchone()[0]}")
    return 0


def cmd_process(args: argparse.Namespace) -> int:
    from .db import DB
    from .pipeline import process
    profile = load_profile()
    db = DB()
    print("Processing new jobs…")
    process(db, profile)
    print(f"\nBy status: {db.status_counts()}")
    return 0


def cmd_score(args: argparse.Namespace) -> int:
    from .db import DB
    from .score import score_jobs
    profile = load_profile()
    score_jobs(DB(), profile, max_jobs=args.max)
    return 0


def cmd_tailor(args: argparse.Namespace) -> int:
    from .db import DB
    from .tailor import tailor_jobs
    profile = load_profile()
    tailor_jobs(DB(), profile, max_jobs=args.max, job_ids=args.job_ids or None)
    return 0


def cmd_apply(args: argparse.Namespace) -> int:
    from .apply.runner import apply_jobs
    from .db import DB
    profile = load_profile()
    live = True if args.live else False if args.test else None
    if args.assist:
        # Every job parked only because a person must clear a check (CAPTCHA, or an emailed code while
        # email isn't connected): open each in a visible window, fully filled; you solve, it submits.
        db = DB()
        ids = []
        for r in db.conn.execute(
                "SELECT j.id, j.score, a.detail FROM jobs j JOIN applications a ON a.id = "
                "(SELECT MAX(id) FROM applications WHERE job_id = j.id) WHERE j.status = 'needs_you' "
                "AND j.score >= ? ORDER BY j.score DESC", (profile.auto_apply.min_score,)):
            if re.search(r"captcha|verification code|uncertain", r["detail"] or "", re.I):
                ids.append(r["id"])
        if not ids:
            print("Nothing waiting for a CAPTCHA or code.")
            return 0
        print(f"{len(ids)} application(s) need you to solve a check. A browser opens for each; "
              f"solve it there (3 minutes each). Nothing is sent unless the site accepts it.")
        apply_jobs(db, profile, live=True, job_ids=ids, headed=True)
        return 0
    if live and not args.job_ids and profile.auto_apply.mode != "live":
        print("Refusing --live for a batch while auto_apply.mode is 'shadow' in profile.yml.\n"
              "Pass job ids to submit specific jobs, or set mode: live after reviewing test fills.", file=sys.stderr)
        return 2
    apply_jobs(DB(), profile, live=live, job_ids=args.job_ids or None, headed=True if args.show else None)
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    from .run import run
    try:
        res = run(no_sweep=args.no_sweep, skip=tuple(args.skip or ()), quiet=args.quiet)
    except RuntimeError as e:   # lock held by another run
        print(e, file=sys.stderr)
        return 3
    return 0 if res["status"] == "ok" else 1


def cmd_schedule(args: argparse.Namespace) -> int:
    from . import schedule
    try:
        if args.action == "on":
            prof = load_profile()
            print(schedule.install(args.time or prof.schedule.time, prof.schedule.also_at))
        elif args.action == "off":
            print(schedule.uninstall())
        else:
            print(schedule.status())
    except RuntimeError as e:
        print(e, file=sys.stderr)
        return 2
    return 0


def cmd_email(args: argparse.Namespace) -> int:
    from .db import DB
    from .mail.account import Account, MailError, help_for
    profile = load_profile()
    acct = None
    if args.action != "list":
        try:
            acct = Account.from_profile(profile)
        except MailError as e:
            print(e, file=sys.stderr)
            return 2
    if args.action == "setup":
        print(f"Mailbox: {acct.address}  (IMAP {acct.imap_host}, SMTP {acct.smtp_host}:{acct.smtp_port})\n"
              f"Use an APP PASSWORD, not your normal password:\n  {help_for(acct.address)}\n"
              "macOS will now ask for it (typing is hidden). It is stored only in your Keychain.\n")
        try:
            acct.save_password_interactive()
        except MailError as e:
            print(e, file=sys.stderr)
            return 2
        args.action = "test"
    if args.action == "test":
        try:
            m = acct.imap()
            m.select("INBOX", readonly=True)
            m.logout()
            print("✅ reading mail works (read-only)")
            s = acct.smtp()
            s.quit()
            print("✅ sending mail works (nothing was sent)")
        except MailError as e:
            print(f"❌ {e}\n   Tip: {help_for(acct.address)}", file=sys.stderr)
            return 1
        if not profile.email.enabled:
            print("\nNow set  email: {enabled: true}  in profile.yml to turn it on.")
        return 0
    if args.action == "sync":
        from .llm import get_backend
        from .mail.inbox import sync
        sync(DB(), profile, backend=get_backend(profile.ai))
        return 0
    db = DB()
    rows = db.conn.execute("SELECT e.*, j.company, j.title FROM emails e LEFT JOIN jobs j ON j.id=e.job_id "
                           "ORDER BY e.created_at DESC LIMIT ?", (args.limit,)).fetchall()
    for r in rows:
        print(f"{r['created_at'][:10]}  {r['category']:<17} {(r['company'] or r['from_name'] or r['from_domain'] or '')[:24]:<24} {r['subject'][:60]}")
    if not rows:
        print("No job-related email yet.")
    return 0


def cmd_outreach(args: argparse.Namespace) -> int:
    from .db import DB
    from .mail import outreach as O
    db = DB()
    profile = load_profile()
    if args.action in ("approve", "skip", "send") and not args.ids:
        print("give one or more outreach ids", file=sys.stderr)
        return 2
    if args.action == "approve":
        for i in args.ids:
            db.conn.execute("UPDATE outreach SET status='approved' WHERE id=? AND status='draft'", (i,))
        print("Approved — they'll be sent in the next run's send window (or use `outreach send`).")
        return 0
    if args.action == "skip":
        for i in args.ids:
            db.conn.execute("UPDATE outreach SET status='skipped' WHERE id=? AND status IN ('draft','approved')", (i,))
        return 0
    if args.action == "send":
        for i in args.ids:
            db.conn.execute("UPDATE outreach SET status='approved' WHERE id=? AND status='draft'", (i,))
            print(f"#{i}: {O.send_one(db, profile, int(i), explicit=True)}")
        return 0
    if args.action == "run":
        from .llm import get_backend
        O.run_outreach(db, profile, get_backend(profile.ai))
        return 0
    rows = db.conn.execute("SELECT * FROM outreach ORDER BY id DESC LIMIT ?", (args.limit,)).fetchall()
    for r in rows:
        print(f"#{r['id']:<4} {r['status']:<9} {r['to_email'][:34]:<34} {r['subject'][:50]}")
        if args.full:
            print("     " + r["body"].replace("\n", "\n     ") + "\n")
    if not rows:
        print("No outreach yet.")
    return 0


def cmd_usage(args: argparse.Namespace) -> int:
    from .db import DB
    rows = DB().token_report(args.days)
    if not rows:
        print("No AI calls recorded yet.")
        return 0
    print(f"{'day':<11}{'kind':<10}{'calls':>6}{'tokens in':>11}{'tokens out':>11}{'≈ $':>9}")
    tot = [0, 0, 0, 0.0]
    for r in rows:
        print(f"{r['day']:<11}{r['kind']:<10}{r['calls']:>6}{r['tokens_in']:>11,}{r['tokens_out']:>11,}{r['cost'] or 0:>9.3f}")
        tot = [tot[0] + r["calls"], tot[1] + r["tokens_in"], tot[2] + r["tokens_out"], tot[3] + (r["cost"] or 0)]
    print(f"{'total':<21}{tot[0]:>6}{tot[1]:>11,}{tot[2]:>11,}{tot[3]:>9.3f}")
    print("($ = list-price equivalent; with the Claude CLI backend this comes out of your Claude plan's usage)")
    return 0


def cmd_pause(args: argparse.Namespace) -> int:
    f = paths.data_home() / "PAUSED"
    f.write_text(f"paused at {__import__('datetime').datetime.now():%Y-%m-%d %H:%M}\n")
    print("⏸  Auto-apply paused. Nothing will be submitted until you run `jobpilot resume`.")
    return 0


def cmd_resume(args: argparse.Namespace) -> int:
    f = paths.data_home() / "PAUSED"
    if f.exists():
        f.replace(paths.data_home() / ".PAUSED.old")   # move, never delete
    print("▶️  Auto-apply resumed.")
    return 0


def cmd_questions(args: argparse.Namespace) -> int:
    import json
    from .db import DB
    db = DB()
    if args.key and args.answer is not None:
        rows = db.conn.execute("SELECT question_key FROM answers WHERE question_key LIKE ?", (args.key + "%",)).fetchall()
        if len(rows) != 1:
            print(f"'{args.key}' matches {len(rows)} questions — use more of the key.", file=sys.stderr)
            return 2
        db.conn.execute("UPDATE answers SET answer=?, updated_at=? WHERE question_key=?",
                        (args.answer, __import__("jobpilot.db", fromlist=["now"]).now(), rows[0][0]))
        print("Saved. Parked applications that needed it will be retried on the next run.")
        return 0
    from .apply.runner import open_question_keys
    live_keys = open_question_keys(db)
    rows = [r for r in db.conn.execute("SELECT * FROM answers ORDER BY answer IS NOT NULL, updated_at DESC")
            if r["answer"] is not None or r["question_key"] in live_keys]
    if not rows:
        print("No questions yet.")
    for r in rows:
        opts = json.loads(r["options"] or "[]")
        state = f"→ {r['answer']}" if r["answer"] is not None else "⏳ waiting for you"
        print(f"• {r['question']}\n    key: {r['question_key'][:60]}\n    {state}" + (f"\n    choices: {', '.join(opts)}" if opts else ""))
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    import json
    from .db import DB
    db = DB()
    rows = db.jobs("id LIKE ?", (args.job_id + "%",))
    if len(rows) != 1:
        print(f"{len(rows)} jobs match '{args.job_id}'")
        return 1
    r = rows[0]
    print(f"{r['title']} — {r['company']}\n{r['location']} · {r['url']}\nstatus: {r['status']}  "
          f"pre-score: {r['prescore']}  AI score: {r['score']}")
    if r["filter_reason"]:
        print(f"filtered: {r['filter_reason']}")
    if r["prescore_json"]:
        p = json.loads(r["prescore_json"])
        print(f"skills matched: {', '.join(p['matched']) or '-'}\nskills missing: {', '.join(p['missing']) or '-'}")
    if r["score_json"]:
        s = json.loads(r["score_json"])
        print(f"\nverdict: {s['verdict']}  skills {s['skills_match']}/10 · seniority {s['seniority_match']}/10 · "
              f"location {s['location_match']}/10 · domain {s['domain_match']}/10")
        print(f"summary: {s['summary']}")
        for k in ("strengths", "gaps", "red_flags"):
            if s[k]:
                print(f"{k}:\n  - " + "\n  - ".join(s[k]))
    return 0


def cmd_dashboard(args: argparse.Namespace) -> int:
    from .web.server import serve
    serve(port=args.port, open_browser=not args.no_browser)
    return 0


def cmd_sources(args: argparse.Namespace) -> int:
    from .db import DB
    db = DB()
    rows = db.source_health()
    if not rows:
        print("No source has run yet. Try: jobpilot scan")
    for r in rows:
        state = "PAUSED until " + r["disabled_until"][:10] if db.source_disabled(r["source"]) else (
            "ok" if not r["consecutive_failures"] else f"{r['consecutive_failures']} failure(s)")
        print(f"{r['source']:<12} {state:<24} last ok: {(r['last_ok'] or '-')[:16]}  "
              f"last count: {r['last_count']}  {('error: ' + r['last_error'][:80]) if r['consecutive_failures'] else ''}")
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    from .db import DB
    db = DB()
    where, params = "1=1", ()
    if args.status:
        where, params = "status=?", (args.status,)
    order = "COALESCE(score,-1) DESC, COALESCE(prescore,-1) DESC, first_seen DESC"
    rows = db.jobs(where, params, order=order, limit=args.limit)
    for r in rows:
        score = f"{r['score']:>3}" if r["score"] is not None else ("p" + f"{r['prescore']:.2f}"[1:] if r["prescore"] is not None else "  -")
        print(f"{r['id'][:7]} {score}  {r['status']:<9} {r['company'][:22]:<22} {r['title'][:48]:<48} {r['location'][:28]:<28} {r['ats']}")
    print(f"\n{len(rows)} shown · by status: {db.status_counts()}")
    return 0


# ---------------------------------------------------------------- main

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="jobpilot", description="Local-first automated job search")
    p.add_argument("--version", action="version", version=f"jobpilot {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("init", help="create ~/jobpilot-data with an example profile + resume")
    s.add_argument("--force", action="store_true", help="overwrite existing files")
    s.set_defaults(func=cmd_init)

    s = sub.add_parser("doctor", help="check setup")
    s.set_defaults(func=cmd_doctor)

    s = sub.add_parser("scan", help="discover jobs from all enabled sources")
    s.add_argument("--only", nargs="+", help="run only these sources (e.g. remoteok jobspy)")
    s.add_argument("--no-sweep", action="store_true", help="skip the slow career-ops full board sweep")
    s.set_defaults(func=cmd_scan)

    s = sub.add_parser("process", help="filter, fetch descriptions, pre-score new jobs")
    s.set_defaults(func=cmd_process)

    s = sub.add_parser("score", help="AI-score the best new jobs (within the daily budget)")
    s.add_argument("--max", type=int, help="score at most N now")
    s.set_defaults(func=cmd_score)

    s = sub.add_parser("tailor", help="tailored resume + cover letter for top-scored jobs (or given ids)")
    s.add_argument("job_ids", nargs="*", help="specific job ids (prefix ok); default: best scored jobs")
    s.add_argument("--max", type=int)
    s.set_defaults(func=cmd_tailor)

    s = sub.add_parser("show", help="show one job's details and score reasons")
    s.add_argument("job_id", help="job id (prefix is enough)")
    s.set_defaults(func=cmd_show)

    s = sub.add_parser("dashboard", help="open the local dashboard in your browser")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--no-browser", action="store_true")
    s.set_defaults(func=cmd_dashboard)

    s = sub.add_parser("sources", help="show health of each job source")
    s.set_defaults(func=cmd_sources)

    s = sub.add_parser("list", help="list jobs, best first")
    s.add_argument("--status", choices=__import__("jobpilot.db", fromlist=["STATUSES"]).STATUSES)
    s.add_argument("-n", "--limit", type=int, default=40)
    s.set_defaults(func=cmd_list)

    s = sub.add_parser("apply", help="fill (and in live mode submit) applications for ready jobs")
    s.add_argument("job_ids", nargs="*", help="id prefixes; default = all ready jobs above auto_apply.min_score")
    g = s.add_mutually_exclusive_group()
    g.add_argument("--test", action="store_true", help="fill + screenshot only, never submit")
    g.add_argument("--live", action="store_true", help="really submit (still gated: no CAPTCHA bypass, daily cap)")
    s.add_argument("--show", action="store_true", help="show the browser window (lets you solve a CAPTCHA)")
    s.add_argument("--assist", action="store_true",
                   help="submit every 80+ job parked on a CAPTCHA/code, one visible window at a time")
    s.set_defaults(func=cmd_apply)

    s = sub.add_parser("run", help="the full loop: inbox → scan → process → score → tailor → apply → outreach → notify")
    s.add_argument("--no-sweep", action="store_true", help="skip the slow once-a-day full ATS sweep")
    s.add_argument("--skip", nargs="*", choices=["inbox", "scan", "process", "score", "tailor", "apply", "outreach"])
    s.add_argument("--quiet", action="store_true", help="log to file only (used by the schedule)")
    s.set_defaults(func=cmd_run)

    s = sub.add_parser("schedule", help="run automatically every day (macOS launchd)")
    s.add_argument("action", choices=["on", "off", "status"], nargs="?", default="status")
    s.add_argument("--time", help="HH:MM, default from profile.yml schedule.time")
    s.set_defaults(func=cmd_schedule)

    s = sub.add_parser("email", help="connect your mailbox: replies → statuses, recruiter outreach")
    s.add_argument("action", nargs="?", default="list", choices=["setup", "test", "sync", "list"])
    s.add_argument("-n", "--limit", type=int, default=30)
    s.set_defaults(func=cmd_email)

    s = sub.add_parser("outreach", help="recruiter emails: list drafts, approve/skip/send, or run")
    s.add_argument("action", nargs="?", default="list", choices=["list", "approve", "skip", "send", "run"])
    s.add_argument("ids", nargs="*", type=int)
    s.add_argument("--full", action="store_true", help="show the email bodies")
    s.add_argument("-n", "--limit", type=int, default=20)
    s.set_defaults(func=cmd_outreach)

    s = sub.add_parser("usage", help="AI tokens + cost per day")
    s.add_argument("--days", type=int, default=7)
    s.set_defaults(func=cmd_usage)

    s = sub.add_parser("pause", help="kill switch: stop all automatic submitting")
    s.set_defaults(func=cmd_pause)
    s = sub.add_parser("resume", help="undo `pause`")
    s.set_defaults(func=cmd_resume)

    s = sub.add_parser("questions", help="list form questions waiting for you, or answer one")
    s.add_argument("key", nargs="?", help="start of a question key")
    s.add_argument("answer", nargs="?", help="your answer (reused on every form that asks it)")
    s.set_defaults(func=cmd_questions)

    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except ConfigError as e:
        print(e, file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
