# JobPilot — Build Plan

An automated, local-first job search autopilot for macOS. It finds jobs every day,
scores them against your resume with AI, tailors a resume + cover letter for the
good ones, and pre-fills applications for you to review and submit.

Free, private (your data never leaves your Mac except to the AI model you choose),
and open source.

---

## 1. What we verified before planning (2026-12-17, on this Mac)

| Check | Result | Consequence for design |
|---|---|---|
| career-ops `scan.mjs --json` in isolated data root (`CAREER_OPS_ROOT`) | ✅ 2 companies → 266 jobs → 43 matched, nothing written to the clone | Reuse it as the main discovery engine, never modify the clone |
| career-ops employer registry | ✅ ~60,000 boards (Greenhouse 6.9k, Ashby 4.1k, SmartRecruiters 5.2k, Workday 3.5k, Workable 3.2k, Lever 2.2k…) | Biggest, most reliable source: official company job boards |
| career-ops `pipeline.md` | Has title/company/location/salary/posted, **no job description** | Need a separate JD fetch step |
| career-ops `fetch-jd.mjs` | Prints JD text; exit 3 = posting closed | Free JD fetch **and** dead-job detection |
| JobSpy: Indeed | ✅ 10 jobs, 0.8s, with descriptions | Use it |
| JobSpy: Glassdoor | ✅ jobs, no descriptions | Use it, fetch JD separately |
| JobSpy: LinkedIn | ❌ HTTP 429 immediately | Optional, off by default, must never break a run |
| JobSpy: ZipRecruiter / Google | ❌ blocked / empty | Off by default |
| Free APIs: RemoteOK, Remotive, Arbeitnow, Himalayas, Jobicy, HN "Who's hiring" | ✅ all HTTP 200 | Add as sources |
| The Muse API | ❌ 404 | Skip |
| `claude -p --tools "" --strict-mcp-config` | ✅ ~3s/job, structured JSON, no tool access | Default AI backend (uses your Claude plan, no API key needed) |
| macOS has no GNU `timeout` | — | All timeouts done in Python, not shell |
| Python 3.14 is default; 3.12 available | pandas/JobSpy safest on 3.12 | Project venv pinned to 3.12 |

## 2. Architecture

```
 launchd (daily 8:00, runs after wake if Mac was asleep)
   │
   ▼
 jobpilot run ──► [lock] ──► DISCOVER ──► NORMALIZE+DEDUP ──► HARD FILTERS
                                │                                  │
     career-ops scan (ATS boards, isolated data root)              ▼
     JobSpy (Indeed, Glassdoor; LinkedIn opt-in)            FETCH JD + LIVENESS
     Free APIs (RemoteOK, Remotive, Arbeitnow, Himalayas,          │
                Jobicy, HN Who's Hiring)                           ▼
                                                     PRESCORE (local, zero tokens)
                                                                   │ top K only
                                                                   ▼
                                                   AI SCORE (budgeted, cached, JSON schema)
                                                                   │ score ≥ threshold
                                                                   ▼
                                                   TAILOR resume + cover letter (fact-guarded)
                                                                   │
                                                                   ▼
                                           NOTIFY (macOS) ──► DASHBOARD (127.0.0.1)
                                                                   │ you click "Apply"
                                                                   ▼
                                           ASSISTED APPLY (browser prefill, YOU press Submit)
```

Storage: one SQLite file (`~/jobpilot-data/jobpilot.db`) + generated files
(`~/jobpilot-data/out/<job>/resume.pdf`, `cover.md`). User data lives **outside** the
git repo so it can never be pushed to GitHub by accident.

```
jobpilot/
  jobpilot/
    config.py        profile.yml load + validation (clear error messages)
    db.py            SQLite schema + migrations (WAL mode)
    models.py        Job dataclass, canonical URL, dedup keys
    sources/         one file per source, common interface, isolated failures
    filters.py       hard rules (title, location, remote, seniority, salary, blacklist, age)
    jd.py            JD fetch via career-ops fetch-jd.mjs → fallback HTML/JSON-LD
    prescore.py      local keyword/skill overlap score
    llm.py           backends: claude CLI (default), Anthropic API, Ollama, Gemini
    score.py         AI fit scoring w/ schema, retries, cache by JD hash
    tailor.py        resume + cover letter, fact-guard check
    render.py        Markdown → HTML → PDF (Playwright, already installed by career-ops)
    apply.py         Playwright prefill for Greenhouse / Lever / Ashby (+ generic)
    notify.py        macOS notifications (+ optional email digest)
    pipeline.py      orchestrator: stages, budgets, run log
    web/             dashboard (stdlib server + one HTML page, no framework)
    cli.py           init / doctor / run / scan / score / tailor / apply / dashboard / schedule
  scheduler/         launchd plist template
  tests/             unit tests + recorded fixtures (no network in tests)
  profile.example.yml
```

## 3. What can go wrong — and the guard for each

### Data & discovery
| # | Risk | Guard |
|---|---|---|
| R1 | A scraper breaks or gets blocked (seen: LinkedIn 429) | Each source runs isolated with its own timeout; failure is logged to `source_health`, run continues. Dashboard shows source health. Auto-disable a source after 5 consecutive failures, re-try weekly. |
| R2 | Same job appears on 3 sites | Canonical URL (strip tracking params) + fuzzy key `company|normalized title|city`. Prefer the ATS-direct copy (has apply form + JD). |
| R3 | Stale / closed jobs | Max posting age filter; `fetch-jd` exit 3 marks closed; re-check liveness before tailoring and before applying. |
| R4 | career-ops changes its `pipeline.md` format after `git pull` | Tolerant parser + contract test on a fixture; fallback: use URLs from `--json` receipt and fetch details per URL. Pin to a known-good commit; `jobpilot doctor` warns on drift. |
| R5 | career-ops scan-history dedups forever, so a test run hides real jobs | JobPilot always passes its **own** `CAREER_OPS_ROOT`; test runs use a throwaway root. |
| R6 | Full 60k-board sweep is slow / impolite | Use career-ops' built-in pacing; full sweep nightly with `--since 3`, never more than once/day; resume from checkpoint. |
| R7 | Getting rate-limited/banned on your home IP | Conservative defaults (low `results_wanted`, delays), no LinkedIn by default, honest User-Agent, respect robots where career-ops does. |

### AI
| # | Risk | Guard |
|---|---|---|
| R8 | Burning your Claude usage scoring 1000 jobs | Two-stage: hard filters + local prescore first, AI only on top K (default 40/day). Cache by JD hash: a job is never scored twice. Daily budget cap. |
| R9 | Prompt injection in a job description ("ignore instructions…") | JD wrapped as untrusted data; `claude -p --tools ""` (no tools, no MCP, no file access); output must match JSON schema or it's discarded. |
| R10 | Malformed AI output | `--json-schema`, validate, 1 retry, then mark `score_failed` (visible, not silent). |
| R11 | **Tailored resume invents experience** (worst failure: gets you rejected or worse) | Tailor may only reorder/rephrase facts from your master resume. Fact-guard pass: every metric, company, title, date, degree, skill in output must exist in the source resume; violations block the PDF and are shown. You review before applying. |
| R12 | Scores drift / are inconsistent | Fixed rubric with sub-scores (skills, seniority, location, domain, comp) + reasons; temperature-free model; store model + prompt version per score. |
| R13 | No Claude CLI / logged out on a scheduled run | `doctor` checks; backend fallback chain (claude CLI → Anthropic API key → Ollama → prescore-only). Run never crashes for this; it degrades and tells you. |

### Applying
| # | Risk | Guard |
|---|---|---|
| R14 | Auto-submitting wrong/low-quality applications, account bans, ToS violations | **Decision (user): full automation.** Auto-submit happens only when ALL gates pass: score ≥ `auto_apply.min_score`, fact-guard passed, every required field filled with high confidence, no CAPTCHA/login, job still live, under daily cap. Anything else → "Needs you" queue. Only on company ATS forms (Greenhouse/Lever/Ashby); never on LinkedIn/Indeed (ToS, bans). First 3 submissions per ATS run in "shadow mode" (filled + screenshot, not submitted) so you can verify the filler. Kill switch: `jobpilot pause`. |
| R15 | Form fields mapped wrong (e.g. visa question) | Only fill fields with high-confidence label match; never guess sensitive answers (visa, sponsorship, EEO, salary). Unknown required question → app parked in "Needs you" with the question; your answer is saved to an **answer bank** and reused next time. Screenshot of every submitted form kept as proof. |
| R16 | CAPTCHAs / logins | Stop and hand over to you; never try to bypass. |
| R17 | Applying twice to same job | Status tracked in DB; apply button disabled after "applied"; dedup across sources (R2). |

### System
| # | Risk | Guard |
|---|---|---|
| R18 | Mac asleep at 8:00 | launchd `StartCalendarInterval` runs missed job on wake. |
| R19 | Two runs overlap | File lock; second run exits cleanly. |
| R20 | Run hangs forever | Per-stage and global timeouts in Python. |
| R21 | DB corruption / lost data | SQLite WAL, atomic writes for files, automatic daily backup copy (keep 7). Never delete user data. |
| R22 | Personal data pushed to GitHub | Data dir outside repo; `.gitignore` for `profile.yml`, `*.pdf`, `*.db`; pre-publish check script that scans for email/phone/resume text. |
| R23 | Dashboard exposed on network | Binds to `127.0.0.1` only; per-launch random token for state-changing requests. |
| R24 | Python/pandas breakage | venv pinned to 3.12, dependencies pinned in `requirements.txt`. |
| R25 | License problems when publishing | career-ops (MIT) used as an external dependency, not copied; JobSpy (MIT) via pip; attribution in README. |

## 4. Why this beats Tsenta (honestly)

| | Tsenta | JobPilot |
|---|---|---|
| Cost | Paid subscription, application credits | Free (uses the AI you already have, or local Ollama) |
| Privacy | Resume + data on their servers | Everything on your Mac |
| Sources | Their feed | ~60k company ATS boards + Indeed/Glassdoor + 6 free APIs, all visible |
| Scoring | Opaque | Sub-scores + written reasons for every job, tunable |
| Resumes | Generated | Tailored but **fact-guarded**: never invents experience |
| Applying | Mass auto-apply | Auto-apply behind quality gates + answer bank; uncertain ones queued for you |
| Proof | — | Screenshot of every submitted form |
| Open source | No | Yes, yours on GitHub |

Where Tsenta is still ahead: a hosted inbox for recruiter replies. (Possible later: Gmail
read-only connector to auto-update statuses.)

## 4b. Decisions from the user (2026-12-17)
- Roles: fully configurable (any titles/keywords), editable later; no hard-coded field.
- Location: United States. Sponsorship: a profile setting, not assumed.
- Applying: automate everything, with the gates in R14/R15.
- Resume: build + test with a sample resume; user swaps in theirs later.

## 5. Build phases (each one tested before the next starts)

| Phase | Deliverable | Done when |
|---|---|---|
| 0 | Skeleton: venv, package, config + validation, SQLite schema, `doctor`, git repo, .gitignore | `jobpilot doctor` passes; tests run |
| 1 | Sources: career-ops adapter, JobSpy, 6 APIs, normalize, dedup, source health | `jobpilot scan` stores real deduped jobs; a broken source doesn't break the run |
| 2 | Filters + JD fetch + liveness + local prescore | Ranked list from `jobpilot list` looks sane on real data |
| 3 | AI scoring: backends, schema, cache, budget, injection hardening | Top jobs have scores + reasons; re-run costs 0 AI calls |
| 4 | Tailoring + fact-guard + PDF | Tailored PDF for a real job; planted fake claim is caught |
| 5 | Dashboard | Browse, filter, change status, open tailored docs |
| 6 | Assisted apply (Greenhouse, Lever, Ashby) | Fields prefilled on a real form, stops before submit |
| 7 | Scheduler + notifications + backups | launchd job runs end-to-end unattended |
| 8 | Publish prep: README, screenshots, privacy scan, LICENSE, GitHub repo | Clean repo with no personal data; you approve before push |

## 6. Build status (2026-12-17)

| Phase | Status | Verified by |
|---|---|---|
| 0 Skeleton, config, DB, doctor | ✅ | tests + `jobpilot doctor` clean |
| 1 Sources | ✅ | live scan: 7 sources, ~300 matching jobs, idempotent re-run |
| 2 Filter, JD fetch, pre-score | ✅ | live: LATAM / too-old / foreign jobs removed |
| 3 AI scoring | ✅ | 40 live scores via Claude CLI, budget enforced |
| 4 Tailoring + fact-check | ✅ | 7 live tailors; invented claims caught and retried |
| 5 Dashboard | ✅ | screenshots light/dark/mobile, XSS + token + host checks |
| 6 Apply (Greenhouse/Lever/Ashby) | ✅ shadow-verified | real GitLab / Ramp / 15Five forms filled (not submitted) and screenshots inspected; local-form live-submit test |
| 7 `run`, schedule, notify | ✅ | live end-to-end run (2m47s); launchd install/remove verified |
| 8 Publish prep | ✅ (not pushed) | README, LICENSE, `scripts/privacy_check.py` clean |

Lessons from real forms (now regression tests):
- Long yes/no questions mentioning "employer"/"location" must never get profile values.
- Autocomplete inputs (Lever location) silently drop typed text → every fill is read back and checked.
- Greenhouse short links (grnh.se) resolve to supported forms → followed before gating.
- Site "autofill from resume" uploaders would overwrite filled fields → skipped.

Not yet live-tested: a real live submission (by design — needs the user's real profile and approval).

## 7. v0.2 — mail, outreach, token diet (2026-12-17)

New risks and their guards:
| Risk | Guard |
|---|---|
| Reading mail changes the user's inbox | IMAP `select(readonly=True)` + `BODY.PEEK` (test asserts read-only) |
| Personal mail stored or sent to AI | header-only pass; bodies fetched only for job-related senders; 500-char snippets; AI only for unclear job mail |
| A late auto-receipt undoes "interview" | forward-only status ranks; rejection never overrides offer |
| Spammy / wrong outreach | published addresses only; compliance/accommodation/privacy blocked; fact-checked; draft mode default; caps, window, cooldown |
| Double-sending an email | intent recorded before send; post-send errors (SMTP quit) never trigger a resend; `sending` rows never auto-retried |
| Bounces hurting sender reputation | no guessed addresses; bounce detection marks contact unusable forever |
| Endless follow-ups | exactly one, threaded, cancelled by any reply/rejection/interview |
| Mail password leak | macOS Keychain via `security`; never in files/logs; privacy scanner |
| Token waste | measured: CLI `--json-schema` = 2 turns → single-turn JSON; boilerplate stripped; no 1h cache writes for one-off postings |
