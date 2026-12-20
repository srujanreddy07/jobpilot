"""SQLite storage (WAL mode, PLAN R21). Single file, migrations by version number."""
from __future__ import annotations

import json
import shutil
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Iterator

from . import paths
from .models import ATS_PREFERENCE, Job

# Job lifecycle. Order matters only for display.
STATUSES = [
    "new",          # discovered, passed hard filters, not yet scored
    "filtered",     # rejected by hard filters (kept, so it is never re-processed)
    "closed",       # posting no longer live
    "scored",       # AI scored
    "tailored",     # resume + cover letter generated
    "needs_you",    # auto-apply blocked: question/CAPTCHA/login/low confidence
    "shadowed",     # filled in shadow mode (not submitted)
    "applied",
    "interview",
    "offer",
    "rejected",
    "skipped",      # user said no
]

MIGRATIONS: list[str] = [
    # v1
    """
    CREATE TABLE jobs (
        id TEXT PRIMARY KEY,
        url TEXT NOT NULL,
        canonical_url TEXT NOT NULL,
        apply_url TEXT DEFAULT '',
        ats TEXT DEFAULT 'other',
        source TEXT NOT NULL,
        sources TEXT DEFAULT '[]',
        dedup_key TEXT NOT NULL,
        company TEXT NOT NULL,
        title TEXT NOT NULL,
        location TEXT DEFAULT '',
        remote INTEGER,
        salary_min REAL, salary_max REAL, currency TEXT DEFAULT '',
        posted_at TEXT,
        first_seen TEXT NOT NULL,
        last_seen TEXT NOT NULL,
        description TEXT DEFAULT '',
        jd_status TEXT DEFAULT 'none',      -- none | ok | closed | failed
        status TEXT NOT NULL DEFAULT 'new',
        filter_reason TEXT DEFAULT '',
        prescore REAL,
        score INTEGER,
        score_json TEXT,
        score_meta TEXT,
        scored_at TEXT,
        notes TEXT DEFAULT '',
        updated_at TEXT NOT NULL
    );
    CREATE INDEX idx_jobs_dedup ON jobs(dedup_key);
    CREATE INDEX idx_jobs_status ON jobs(status);
    CREATE INDEX idx_jobs_score ON jobs(score);

    CREATE TABLE runs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        started_at TEXT NOT NULL,
        finished_at TEXT,
        status TEXT NOT NULL DEFAULT 'running',  -- running | ok | partial | failed
        stats TEXT DEFAULT '{}',
        error TEXT DEFAULT ''
    );

    CREATE TABLE source_health (
        source TEXT PRIMARY KEY,
        last_ok TEXT, last_error TEXT DEFAULT '', last_error_at TEXT,
        consecutive_failures INTEGER DEFAULT 0,
        last_count INTEGER DEFAULT 0,
        disabled_until TEXT
    );

    CREATE TABLE documents (
        job_id TEXT NOT NULL,
        kind TEXT NOT NULL,              -- resume_md | resume_pdf | cover_md
        path TEXT NOT NULL,
        factcheck TEXT DEFAULT '{}',
        ok INTEGER DEFAULT 1,
        created_at TEXT NOT NULL,
        PRIMARY KEY (job_id, kind)
    );

    CREATE TABLE applications (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        job_id TEXT NOT NULL,
        mode TEXT NOT NULL,              -- shadow | live | manual
        result TEXT NOT NULL,            -- submitted | shadowed | needs_you | error
        detail TEXT DEFAULT '',
        screenshot TEXT DEFAULT '',
        fields TEXT DEFAULT '{}',
        created_at TEXT NOT NULL
    );

    CREATE TABLE answers (
        question_key TEXT PRIMARY KEY,
        question TEXT NOT NULL,
        answer TEXT,                     -- NULL = waiting for the user
        first_job_id TEXT,
        updated_at TEXT NOT NULL
    );

    CREATE TABLE usage (
        day TEXT NOT NULL,
        kind TEXT NOT NULL,              -- score | tailor | apply
        count INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (day, kind)
    );
    """,
    # v2
    """
    CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
    """,
    # v3
    """
    ALTER TABLE jobs ADD COLUMN prescore_json TEXT;
    ALTER TABLE jobs ADD COLUMN jd_detail TEXT DEFAULT '';
    """,
    # v4 — choices offered by the form, so the dashboard can show a picker instead of free text
    """
    ALTER TABLE answers ADD COLUMN options TEXT DEFAULT '[]';
    """,
    # v5 — token accounting per AI call
    """
    CREATE TABLE llm_calls (
        id INTEGER PRIMARY KEY, day TEXT NOT NULL, kind TEXT NOT NULL, model TEXT,
        input INTEGER DEFAULT 0, output INTEGER DEFAULT 0, cache_read INTEGER DEFAULT 0,
        cache_write INTEGER DEFAULT 0, cost_usd REAL DEFAULT 0, job_id TEXT, created_at TEXT
    );
    CREATE INDEX llm_calls_day ON llm_calls(day);
    """,
    # v6 — mail: inbox events, recruiter contacts, outreach emails
    """
    CREATE TABLE emails (
        message_id TEXT PRIMARY KEY, received_at TEXT, from_addr TEXT, from_name TEXT, from_domain TEXT,
        subject TEXT, snippet TEXT, category TEXT, confidence TEXT, job_id TEXT, outreach_id INTEGER,
        how TEXT, seen_by_user INTEGER DEFAULT 0, created_at TEXT
    );
    CREATE INDEX emails_job ON emails(job_id);
    CREATE TABLE contacts (
        id INTEGER PRIMARY KEY, company_key TEXT NOT NULL, email TEXT NOT NULL, name TEXT DEFAULT '',
        role TEXT DEFAULT '', source TEXT NOT NULL, source_url TEXT DEFAULT '', rank INTEGER DEFAULT 0,
        created_at TEXT, UNIQUE(company_key, email)
    );
    CREATE TABLE outreach (
        id INTEGER PRIMARY KEY, job_id TEXT NOT NULL, company_key TEXT NOT NULL, to_email TEXT NOT NULL,
        to_name TEXT DEFAULT '', contact_source TEXT, subject TEXT, body TEXT,
        status TEXT NOT NULL DEFAULT 'draft',       -- draft | approved | sent | replied | bounced | skipped
        message_id TEXT, sent_at TEXT, followup_due TEXT, followup_message_id TEXT, followup_sent_at TEXT,
        reply_at TEXT, error TEXT DEFAULT '', created_at TEXT
    );
    CREATE INDEX outreach_company ON outreach(company_key);
    """,
    # v7 — replies to recruiters who wrote first
    """
    ALTER TABLE outreach ADD COLUMN in_reply_to TEXT DEFAULT '';
    ALTER TABLE outreach ADD COLUMN kind TEXT DEFAULT 'cold';      -- cold | inbound_reply
    """,
]


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def today() -> str:
    return date.today().isoformat()


class DB:
    def __init__(self, path: Path | None = None):
        self.path = path or paths.db_path()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.execute("PRAGMA busy_timeout=30000")
        self._migrate()

    def close(self) -> None:
        self.conn.close()

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            yield self.conn
            self.conn.execute("COMMIT")
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise

    def _migrate(self) -> None:
        version = self.conn.execute("PRAGMA user_version").fetchone()[0]
        for i, sql in enumerate(MIGRATIONS[version:], start=version + 1):
            with self.tx() as c:
                for stmt in [s for s in sql.split(";") if s.strip()]:
                    c.execute(stmt)
                c.execute(f"PRAGMA user_version={i}")
        self._rekey_if_needed()

    def _rekey_if_needed(self) -> None:
        from .models import DEDUP_KEY_VERSION, dedup_key
        r = self.conn.execute("SELECT value FROM meta WHERE key='dedup_key_version'").fetchone()
        if r and int(r[0]) == DEDUP_KEY_VERSION:
            return
        with self.tx() as c:
            for row in c.execute("SELECT id, company, title, location FROM jobs").fetchall():
                c.execute("UPDATE jobs SET dedup_key=? WHERE id=?",
                          (dedup_key(row["company"], row["title"], row["location"]), row["id"]))
            c.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('dedup_key_version',?)", (str(DEDUP_KEY_VERSION),))

    # ---------- jobs ----------

    def upsert_job(self, job: Job) -> tuple[str, bool]:
        """Insert a job or merge it into an existing copy. Returns (job_id, is_new).

        Dedup (PLAN R2): same canonical URL → same row. Otherwise same
        company|title|city key → same row, and the better-sourced URL wins
        (direct ATS beats aggregator).
        """
        ts = now()
        c = self.conn
        row = c.execute("SELECT * FROM jobs WHERE id=?", (job.id,)).fetchone()
        if row is None:
            row = c.execute(
                "SELECT * FROM jobs WHERE dedup_key=? ORDER BY first_seen LIMIT 1", (job.key,)
            ).fetchone()
        if row is None:
            c.execute(
                """INSERT INTO jobs (id,url,canonical_url,apply_url,ats,source,sources,dedup_key,company,title,
                   location,remote,salary_min,salary_max,currency,posted_at,first_seen,last_seen,description,
                   jd_status,status,updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (job.id, job.url, job.canonical, job.apply_url, job.ats, job.source, json.dumps([job.source]),
                 job.key, job.company, job.title, job.location,
                 None if job.remote is None else int(job.remote),
                 job.salary_min, job.salary_max, job.currency, job.posted_at, ts, ts,
                 job.description, "ok" if len(job.description) >= 400 else "none", "new", ts),
            )
            return job.id, True

        # Merge into existing row.
        sources = set(json.loads(row["sources"] or "[]")) | {job.source}
        updates: dict = {"last_seen": ts, "sources": json.dumps(sorted(sources)), "updated_at": ts}
        if ATS_PREFERENCE.get(job.ats, 5) > ATS_PREFERENCE.get(row["ats"], 5):
            # Better copy found: switch the link but keep the row (and its id/history).
            updates.update(url=job.url, canonical_url=job.canonical, ats=job.ats,
                           apply_url=job.apply_url or row["apply_url"])
        if len(job.description) > len(row["description"] or ""):
            updates["description"] = job.description
            if len(job.description) >= 400 and row["jd_status"] in ("none", "failed"):
                updates["jd_status"] = "ok"
        for col in ("salary_min", "salary_max", "posted_at", "remote"):
            val = getattr(job, col)
            if row[col] is None and val is not None:
                updates[col] = int(val) if col == "remote" else val
        if not row["currency"] and job.currency:
            updates["currency"] = job.currency
        self.update_job(row["id"], **updates)
        return row["id"], False

    def update_job(self, job_id: str, **fields) -> None:
        if not fields:
            return
        fields.setdefault("updated_at", now())
        cols = ", ".join(f"{k}=?" for k in fields)
        self.conn.execute(f"UPDATE jobs SET {cols} WHERE id=?", (*fields.values(), job_id))

    def get_job(self, job_id: str) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()

    def jobs(self, where: str = "1=1", params: tuple = (), order: str = "first_seen DESC",
             limit: int | None = None) -> list[sqlite3.Row]:
        sql = f"SELECT * FROM jobs WHERE {where} ORDER BY {order}"
        if limit:
            sql += f" LIMIT {int(limit)}"
        return self.conn.execute(sql, params).fetchall()

    def status_counts(self) -> dict[str, int]:
        return {r[0]: r[1] for r in self.conn.execute("SELECT status, COUNT(*) FROM jobs GROUP BY status")}

    # ---------- usage budgets (PLAN R8) ----------

    def usage(self, kind: str, day: str | None = None) -> int:
        r = self.conn.execute("SELECT count FROM usage WHERE day=? AND kind=?", (day or today(), kind)).fetchone()
        return r[0] if r else 0

    def record_llm(self, kind: str, usage: dict | None, job_id: str | None = None) -> None:
        if not usage:
            return
        self.conn.execute("INSERT INTO llm_calls(day,kind,model,input,output,cache_read,cache_write,cost_usd,job_id,created_at) "
                          "VALUES(?,?,?,?,?,?,?,?,?,?)",
                          (today(), kind, usage["model"], usage["input"], usage["output"], usage["cache_read"],
                           usage["cache_write"], usage["cost_usd"], job_id, now()))

    def token_report(self, days: int = 7) -> list:
        return self.conn.execute(
            "SELECT day, kind, COUNT(*) calls, SUM(input+cache_read+cache_write) tokens_in, SUM(output) tokens_out, "
            "ROUND(SUM(cost_usd),4) cost FROM llm_calls WHERE day >= date('now', ?) GROUP BY day, kind ORDER BY day DESC, kind",
            (f"-{days} days",)).fetchall()

    def bump_usage(self, kind: str, n: int = 1) -> None:
        self.conn.execute(
            "INSERT INTO usage(day,kind,count) VALUES(?,?,?) "
            "ON CONFLICT(day,kind) DO UPDATE SET count=count+excluded.count",
            (today(), kind, n),
        )

    # ---------- source health (PLAN R1) ----------

    def source_ok(self, source: str, count: int) -> None:
        self.conn.execute(
            """INSERT INTO source_health(source,last_ok,consecutive_failures,last_count) VALUES(?,?,0,?)
               ON CONFLICT(source) DO UPDATE SET last_ok=excluded.last_ok, consecutive_failures=0,
               last_count=excluded.last_count, disabled_until=NULL""",
            (source, now(), count),
        )

    def source_failed(self, source: str, error: str, disable_after: int = 5, disable_days: int = 7) -> None:
        ts = now()
        self.conn.execute(
            """INSERT INTO source_health(source,last_error,last_error_at,consecutive_failures) VALUES(?,?,?,1)
               ON CONFLICT(source) DO UPDATE SET last_error=excluded.last_error,
               last_error_at=excluded.last_error_at, consecutive_failures=consecutive_failures+1""",
            (source, error[:500], ts),
        )
        r = self.conn.execute("SELECT consecutive_failures FROM source_health WHERE source=?", (source,)).fetchone()
        if r and r[0] >= disable_after:
            until = datetime.now(timezone.utc).timestamp() + disable_days * 86400
            self.conn.execute(
                "UPDATE source_health SET disabled_until=? WHERE source=?",
                (datetime.fromtimestamp(until, timezone.utc).isoformat(timespec="seconds"), source),
            )

    def source_disabled(self, source: str) -> bool:
        r = self.conn.execute("SELECT disabled_until FROM source_health WHERE source=?", (source,)).fetchone()
        return bool(r and r[0] and r[0] > now())

    def source_health(self) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM source_health ORDER BY source").fetchall()

    # ---------- runs ----------

    def start_run(self) -> int:
        cur = self.conn.execute("INSERT INTO runs(started_at) VALUES(?)", (now(),))
        return int(cur.lastrowid)

    def finish_run(self, run_id: int, status: str, stats: dict, error: str = "") -> None:
        self.conn.execute(
            "UPDATE runs SET finished_at=?, status=?, stats=?, error=? WHERE id=?",
            (now(), status, json.dumps(stats), error[:4000], run_id),
        )

    def last_runs(self, n: int = 10) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM runs ORDER BY id DESC LIMIT ?", (n,)).fetchall()

    # ---------- backups (PLAN R21) ----------

    def backup(self, keep: int = 7) -> Path:
        dest_dir = paths.backups_dir()
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / f"jobpilot-{today()}.db"
        bconn = sqlite3.connect(dest)
        with bconn:
            self.conn.backup(bconn)
        bconn.close()
        olds = sorted(dest_dir.glob("jobpilot-*.db"))
        for old in olds[:-keep]:
            # Old backups are moved to a trash folder, never hard-deleted.
            trash = dest_dir / ".old"
            trash.mkdir(exist_ok=True)
            shutil.move(str(old), trash / old.name)
        return dest
