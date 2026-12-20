"""Local dashboard (PLAN R23). Standard library only.

Security: binds 127.0.0.1; rejects requests whose Host header isn't ours (DNS rebinding);
every state-changing request must carry the per-launch token; files are served only from
the output dir.
"""
from __future__ import annotations

import json
import mimetypes
import secrets
import threading
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from .. import paths
from ..db import DB, STATUSES, now

TOKEN = secrets.token_urlsafe(24)
USER_STATUSES = {"new", "scored", "tailored", "needs_you", "applied", "interview", "offer", "rejected", "skipped"}

LIST_COLS = ("id, company, title, location, remote, salary_min, salary_max, currency, posted_at, first_seen, "
             "status, score, prescore, ats, url, source, sources, filter_reason")


def _row(r) -> dict:
    return {k: r[k] for k in r.keys()}


class Handler(BaseHTTPRequestHandler):
    server_version = "JobPilot"
    allowed_hosts: set[str] = set()

    def log_message(self, fmt, *args):  # keep the terminal quiet
        pass

    # ---------- helpers ----------
    def _send(self, code: int, body: bytes, ctype: str = "application/json", extra: dict | None = None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code: int = 200):
        self._send(code, json.dumps(obj, default=str).encode())

    def _err(self, code: int, msg: str):
        self._json({"error": msg}, code)

    def _host_ok(self) -> bool:
        return self.headers.get("Host", "") in self.allowed_hosts

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if n > 1_000_000:
            return {}
        try:
            return json.loads(self.rfile.read(n) or b"{}")
        except json.JSONDecodeError:
            return {}

    # ---------- routing ----------
    def do_GET(self):
        if not self._host_ok():
            return self._err(403, "bad host")
        url = urlsplit(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        parts = [p for p in url.path.split("/") if p]
        try:
            if url.path in ("/", "/index.html"):
                html = resources.files("jobpilot.web").joinpath("index.html").read_text(encoding="utf-8")
                return self._send(200, html.replace("__TOKEN__", TOKEN).encode(), "text/html; charset=utf-8",
                                  {"Content-Security-Policy": "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                                   "script-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'"})
            if url.path == "/api/jobs":
                return self._json(self.api_jobs(q))
            if url.path == "/api/stats":
                return self._json(self.api_stats())
            if url.path == "/api/answers":
                from ..apply.runner import open_question_keys
                db = DB()
                live_keys = open_question_keys(db)
                return self._json([_row(r) for r in db.conn.execute(
                    "SELECT * FROM answers ORDER BY answer IS NOT NULL, updated_at DESC")
                    if r["answer"] is not None or r["question_key"] in live_keys])
            if url.path == "/api/inbox":
                db = DB()
                return self._json([_row(r) for r in db.conn.execute(
                    "SELECT e.message_id, e.created_at, e.received_at, e.from_addr, e.from_name, e.subject, e.snippet, "
                    "e.category, e.confidence, e.job_id, e.how, j.company, j.title FROM emails e "
                    "LEFT JOIN jobs j ON j.id=e.job_id ORDER BY e.created_at DESC LIMIT 200")])
            if url.path == "/api/outreach":
                db = DB()
                return self._json([_row(r) for r in db.conn.execute(
                    "SELECT o.*, j.company, j.title FROM outreach o LEFT JOIN jobs j ON j.id=o.job_id "
                    "ORDER BY CASE o.status WHEN 'draft' THEN 0 WHEN 'approved' THEN 1 ELSE 2 END, o.id DESC LIMIT 200")])
            if url.path == "/api/usage":
                db = DB()
                return self._json([_row(r) for r in db.token_report(14)])
            if len(parts) == 3 and parts[:2] == ["api", "job"]:
                return self.api_job(parts[2])
            if len(parts) == 3 and parts[0] == "files":
                return self.serve_file(parts[1], unquote(parts[2]))
            return self._err(404, "not found")
        except Exception as e:  # noqa: BLE001
            return self._err(500, f"{type(e).__name__}: {e}")

    def do_POST(self):
        if not self._host_ok():
            return self._err(403, "bad host")
        if not secrets.compare_digest(self.headers.get("X-JobPilot-Token", ""), TOKEN):
            return self._err(403, "missing or wrong token (reload the page)")
        parts = [p for p in urlsplit(self.path).path.split("/") if p]
        body = self._body()
        try:
            if len(parts) == 4 and parts[:2] == ["api", "job"] and parts[3] == "status":
                return self.set_status(parts[2], body)
            if len(parts) == 4 and parts[:2] == ["api", "job"] and parts[3] == "notes":
                db = DB()
                db.update_job(parts[2], notes=str(body.get("notes", ""))[:5000])
                return self._json({"ok": True})
            if parts == ["api", "answers"]:
                return self.save_answer(body)
            if parts == ["api", "inbox", "seen"]:
                DB().conn.execute("UPDATE emails SET seen_by_user=1 WHERE seen_by_user=0")
                return self._json({"ok": True})
            if len(parts) == 3 and parts[:2] == ["api", "outreach"]:
                return self.outreach_action(int(parts[2]), body)
            return self._err(404, "not found")
        except Exception as e:  # noqa: BLE001
            return self._err(500, f"{type(e).__name__}: {e}")

    # ---------- API ----------
    def api_jobs(self, q: dict) -> dict:
        db = DB()
        where, params = ["1=1"], []
        status = q.get("status", "active")
        if status == "active":
            where.append("status IN ('new','scored','tailored','needs_you','shadowed')")
        elif status == "pipeline":
            where.append("status IN ('applied','interview','offer')")
        elif status in STATUSES:
            where.append("status=?")
            params.append(status)
        if q.get("q"):
            where.append("(title LIKE ? OR company LIKE ? OR location LIKE ?)")
            params += [f"%{q['q']}%"] * 3
        if q.get("remote") == "1":
            where.append("(remote=1 OR location LIKE '%remote%')")
        order = {"score": "COALESCE(score,-1) DESC, COALESCE(prescore,0) DESC",
                 "new": "first_seen DESC", "posted": "COALESCE(posted_at,'') DESC",
                 "salary": "COALESCE(salary_max,0) DESC"}.get(q.get("sort", "score"))
        limit = min(int(q.get("limit", 300)), 2000)
        rows = db.conn.execute(f"SELECT {LIST_COLS} FROM jobs WHERE {' AND '.join(where)} ORDER BY {order} LIMIT {limit}",
                               params).fetchall()
        return {"jobs": [_row(r) for r in rows]}

    def api_stats(self) -> dict:
        db = DB()
        from ..config import ConfigError, load_profile
        try:
            p = load_profile()
            budgets = {"score": [db.usage("score"), p.ai.daily_score_budget],
                       "tailor": [db.usage("tailor"), p.ai.daily_tailor_budget],
                       "apply": [db.usage("apply"), p.auto_apply.daily_cap]}
            mode = {"auto_apply": p.auto_apply.enabled, "mode": p.auto_apply.mode, "name": p.candidate.name}
        except ConfigError:
            budgets, mode = {}, {}
        from ..apply.runner import open_question_keys
        live_keys = open_question_keys(db)
        waiting = sum(1 for (k,) in db.conn.execute("SELECT question_key FROM answers WHERE answer IS NULL") if k in live_keys)
        drafts = db.conn.execute("SELECT COUNT(*) FROM outreach WHERE status='draft'").fetchone()[0]
        unseen = db.conn.execute("SELECT COUNT(*) FROM emails WHERE category IN "
                                 "('interview','assessment','offer','recruiter_inbound','reply') AND seen_by_user=0").fetchone()[0]
        return {
            "counts": db.status_counts(), "budgets": budgets, "settings": mode, "waiting_questions": waiting,
            "outreach_drafts": drafts, "inbox_news": unseen,
            "sources": [_row(r) for r in db.source_health()],
            "runs": [_row(r) for r in db.last_runs(5)],
            "paused": (paths.data_home() / "PAUSED").exists(),
        }

    def api_job(self, job_id: str):
        db = DB()
        r = db.get_job(job_id)
        if not r:
            return self._err(404, "no such job")
        job = _row(r)
        for k in ("score_json", "prescore_json", "sources"):
            job[k] = json.loads(job[k]) if job.get(k) else None
        docs = [_row(d) for d in db.conn.execute("SELECT * FROM documents WHERE job_id=?", (job_id,))]
        for d in docs:
            d["name"] = Path(d["path"]).name
            d["factcheck"] = json.loads(d["factcheck"] or "{}")
        job["documents"] = docs
        job["applications"] = [_row(a) for a in db.conn.execute(
            "SELECT id, mode, result, detail, screenshot, created_at FROM applications WHERE job_id=? ORDER BY id DESC", (job_id,))]
        return self._json(job)

    def set_status(self, job_id: str, body: dict):
        st = body.get("status")
        if st not in USER_STATUSES:
            return self._err(400, f"status must be one of {sorted(USER_STATUSES)}")
        db = DB()
        if not db.get_job(job_id):
            return self._err(404, "no such job")
        db.update_job(job_id, status=st)
        if st == "applied":
            db.conn.execute("INSERT INTO applications(job_id,mode,result,detail,created_at) VALUES(?,?,?,?,?)",
                            (job_id, "manual", "submitted", "marked applied in dashboard", now()))
        return self._json({"ok": True})

    def outreach_action(self, oid: int, body: dict):
        db = DB()
        o = db.conn.execute("SELECT * FROM outreach WHERE id=?", (oid,)).fetchone()
        if not o:
            return self._err(404, "no such email")
        act = body.get("action")
        if o["status"] not in ("draft", "approved"):
            return self._err(409, f"already {o['status']}")
        if act == "save":
            subj, text = str(body.get("subject", ""))[:150].strip(), str(body.get("body", ""))[:5000]
            if not subj or not text.strip():
                return self._err(400, "subject and body required")
            db.conn.execute("UPDATE outreach SET subject=?, body=? WHERE id=?", (subj, text, oid))
            return self._json({"ok": True})
        if act == "skip":
            db.conn.execute("UPDATE outreach SET status='skipped' WHERE id=?", (oid,))
            return self._json({"ok": True})
        if act == "send":      # an explicit click by you = approval; caps, cooldown and bounce checks still apply
            from ..config import load_profile
            from ..mail.outreach import send_one
            db.conn.execute("UPDATE outreach SET status='approved' WHERE id=?", (oid,))
            res = send_one(db, load_profile(), oid, explicit=True, log=lambda m: None)
            return self._json({"ok": res == "sent", "result": res})
        return self._err(400, "action must be save, skip or send")

    def save_answer(self, body: dict):
        key, ans = str(body.get("question_key", "")), body.get("answer")
        if not key or ans is None:
            return self._err(400, "question_key and answer required")
        db = DB()
        cur = db.conn.execute("UPDATE answers SET answer=?, updated_at=? WHERE question_key=?",
                              (str(ans)[:2000], now(), key))
        if not cur.rowcount:
            return self._err(404, "unknown question")
        # Parked jobs stay in needs_you; the next apply run retries each one whose questions are
        # now ALL answered (runner._unblocked), so a job never resumes with a question still open.
        return self._json({"ok": True})

    def serve_file(self, job_id: str, name: str):
        db = DB()
        doc = db.conn.execute("SELECT path FROM documents WHERE job_id=? AND path LIKE ?",
                              (job_id, f"%/{name}")).fetchone()
        shot = db.conn.execute("SELECT screenshot FROM applications WHERE job_id=? AND screenshot LIKE ?",
                               (job_id, f"%/{name}")).fetchone()
        path = Path((doc or shot)[0]) if (doc or shot) else None
        if not path:
            return self._err(404, "no such file")
        root = paths.data_home().resolve()
        rp = path.resolve()
        if root not in rp.parents or not rp.is_file():
            return self._err(403, "outside data dir")
        ctype = mimetypes.guess_type(rp.name)[0] or "application/octet-stream"
        if ctype == "text/markdown":
            ctype = "text/plain; charset=utf-8"
        self._send(200, rp.read_bytes(), ctype, {"Content-Disposition": f'inline; filename="{rp.name}"'})


def serve(port: int = 8765, open_browser: bool = True) -> None:
    Handler.allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    url = f"http://127.0.0.1:{port}/"
    print(f"JobPilot dashboard: {url}   (Ctrl+C to stop)")
    if open_browser:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
