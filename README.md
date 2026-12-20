# JobPilot: an autonomous, guard-railed LLM agent for job search

[![ci](https://github.com/srujanreddy07/jobpilot/actions/workflows/ci.yml/badge.svg)](https://github.com/srujanreddy07/jobpilot/actions/workflows/ci.yml)
![python](https://img.shields.io/badge/python-3.11%E2%80%933.13-blue)
![tests](https://img.shields.io/badge/tests-146%20passing-brightgreen)
![license](https://img.shields.io/badge/license-MIT-green)

JobPilot is a local job-search agent for macOS. Each day it:
- finds new postings across **7 sources and ~15,000 company career boards**
- ranks them against your resume with an LLM
- writes a tailored resume and cover letter that a **fact-checker blocks from inventing anything**
- fills in Greenhouse, Lever, Ashby and other application forms with Playwright, and screenshots every one
- watches your inbox for replies

There's no account and no subscription, and your data stays on your Mac.

<p align="center"><img src="docs/dashboard.png" width="860" alt="JobPilot dashboard: jobs ranked by AI fit score with salary, age, ATS and status"></p>

## Highlights

| | |
|---|---|
| **Scale** | ~5,800 lines of Python, **146 tests** · 7 job sources plus a daily sweep of ~15K Greenhouse/Lever/Ashby boards |
| **Cost engineering** | AI cost per scored job cut **46%, from $0.035 to $0.019**, measured on real calls:<br>• single-turn JSON instead of a second structured-output turn: ~60% fewer output tokens<br>• boilerplate stripped from postings: 21% less input<br>• prompt caching turned off where it never paid back |
| **Guardrails** | **Fact-checker:** rejects any skill, number, employer or date in tailored text that isn't in the real resume, then retries or falls back.<br>**Prompt injection:** postings are treated as untrusted input and injection attempts are flagged.<br>**Post-fill audit:** re-reads every submitted form. |
| **Safety by default** | Shadow mode is on by default, so forms are filled but never submitted. Live mode needs a score threshold, a passed fact-check, every required answer, no CAPTCHA and a daily cap. There's also a kill switch, and an application is never retried, so you can't apply twice. |
| **Found by testing on real forms** | On a real Ashby form, a fill reported "11 fields filled, 0 blockers" while 12 required fields were still empty. The screenshot showed it. That led to the **post-fill audit**: a required field that is still empty now blocks the job, and regression fixtures reproduce the form. |

<p align="center"><img src="docs/job_detail.png" width="860" alt="Job detail: 88/100 fit score with skills, seniority, location and domain bars, reasons it fits, and gaps"></p>

## How it works

```mermaid
flowchart LR
    S["<b>Scan</b><br/>career-ops boards · Indeed<br/>RemoteOK · Remotive · Himalayas<br/>Jobicy · HN Who's Hiring"] --> F["<b>Filter + dedup</b><br/>titles, US location traps,<br/>level, salary, sponsorship"]
    F --> P["<b>Pre-score</b><br/>free, local:<br/>skills, title, seniority"]
    P --> L["<b>LLM score</b><br/>0–100 + reasons,<br/>gaps, red flags<br/>(daily budget)"]
    L --> T["<b>Tailor</b><br/>resume + cover letter<br/>→ fact-checker<br/>→ 1-page PDF"]
    T --> A["<b>Apply</b><br/>Playwright fill<br/>→ post-fill audit<br/>→ screenshot<br/>(shadow by default)"]
    A --> M["<b>Inbox</b><br/>IMAP, read-only:<br/>interview / rejected / offer"]
    A -.unanswerable question.-> N["<b>Needs you</b><br/>answer once,<br/>reused everywhere"]
```

**Design choices worth a look:**
- **LLM only where it adds value.** Filtering, dedup and pre-scoring are deterministic and free, so the paid model only sees
  the most promising jobs. Factual form answers (school, degree, graduation date) come from the resume, not the model.
- **Deterministic checks around generated text.** [`factcheck.py`](jobpilot/factcheck.py) extracts claims from the
  model's output and verifies each one against the source resume. It's a rule, not a second LLM call.
- **Form understanding in the page.** [`apply/fields.js`](jobpilot/apply/fields.js) finds each field's question
  in the DOM, including fieldsets with no legend, ARIA comboboxes, `aria-pressed` button groups, CSS-only "required"
  markers and date pickers. Every value is read back after it's filled.
- **Pluggable AI backends:** the Claude Code CLI, the Anthropic API, Ollama for fully local models, or none at all.

## What it does each day

```
inbox ─► scan ─► filter ─► pre-score ─► AI score ─► tailor ─► apply ─► outreach ─► notify
```

| Step | Details |
|---|---|
| **Scan** | career-ops' ~15k Greenhouse/Lever/Ashby company boards (once a day), Indeed via JobSpy, RemoteOK, Remotive, Himalayas, Jobicy and HN "Who is hiring". Each source is isolated: if one breaks, the rest still run, and a source that keeps failing is paused for a week. |
| **Filter** | Your titles and exclusions, US location (including "Remote (LATAM)"-style traps), age, salary floor, level and (optionally) "no sponsorship" postings. The same job from several sources is kept once, with the best link. |
| **Pre-score** | Free local ranking by skill overlap, title fit and seniority gap, so AI calls go to the most promising jobs only. |
| **AI score** | 0–100 fit with reasons, gaps and red flags, within a daily budget you set. |
| **Tailor** | A rewritten resume and cover letter per job. A fact-checker rejects any skill, number, employer or date not in your real resume and retries. If it still fails, your original resume is used. Output is a one-page ATS-friendly PDF. |
| **Apply** | Fills Greenhouse, Lever, Ashby and any simple no-account form on company sites. It clicks "Apply" and finds forms inside iframes. Your standard answers, facts from your resume and fact-checked AI answers to open questions ("Why us?") mean far fewer stops. Anything it can't answer goes to **Needs you** once and is then reused. Demographic questions are always declined. CAPTCHAs and login walls are never bypassed. |
| **Inbox** | Reads your mailbox without changing anything. When a company replies, the job moves to Interview, Assessment, Rejected or Offer, and you get an instant alert. If a recruiter emails you first, a reply draft waits for you. |
| **Outreach** | For strong matches you've applied to, it finds a recruiting address **published** in the posting or on the company's site, writes a short fact-checked note with your resume attached, and sends it after your OK (or automatically, within limits). It follows up once, and stops when anyone replies. |
| **Notify** | One macOS notification: replies, strong matches, applications sent, questions waiting. |

The dashboard (`jobpilot dashboard`) shows everything: ranked jobs, scores and reasons,
documents, application screenshots, the Needs-you queue and source health.

## Install (macOS)

Requires Python 3.11–3.13, Node 18+ and git.

```bash
git clone https://github.com/srujanreddy07/jobpilot && cd jobpilot
python3.12 -m venv .venv && source .venv/bin/activate
pip install -e .
playwright install chromium

# the job-board engine (used as-is, never modified)
git clone --depth 1 https://github.com/career-ops-hq/career-ops ~/projects/career-ops
(cd ~/projects/career-ops && npm install)

jobpilot init      # creates ~/jobpilot-data/ with profile.yml + resume.md to edit
jobpilot doctor    # checks everything; fix what it reports
```

**AI backend** (set `ai.backend` in `profile.yml`):
- `claude_cli` (default): uses your logged-in [Claude Code](https://claude.com/claude-code) CLI, with no API key.
- `anthropic_api`: run `pip install -e ".[api]"`, then `ant auth login` or set `ANTHROPIC_API_KEY`.
- `ollama`: fully local models.
- `none`: no AI. Jobs are ranked by the local pre-score only.

## Use

```bash
jobpilot run               # the whole daily loop (add --no-sweep to skip the slow board sweep)
jobpilot dashboard         # review jobs, answer questions, see screenshots
jobpilot schedule on       # run every day at schedule.time (launchd; catches up after sleep)
```

Step by step: `scan`, `process`, `score`, `tailor`, `apply`, `email`, `outreach`, `usage`, `list`,
`show <id>`, `questions`, `sources`. See [FEATURES.md](FEATURES.md) for everything plus the changelog. Run `jobpilot <command> -h` for details.

## Email (replies + recruiter outreach)

```bash
jobpilot email setup     # asks for an APP PASSWORD (Gmail: Google Account → Security → App passwords)
                         # stored in the macOS Keychain only; then tests reading + sending (sends nothing)
```
Then set `email.enabled: true` (and optionally `outreach.enabled: true`) in `profile.yml`.

- Reading is **read-only**: nothing is marked read, moved or deleted. JobPilot only stores a short snippet of
  job-related mail, and personal mail is never stored.
- Outreach starts in `mode: draft`. Review the drafts in the dashboard's **Outreach** tab (edit, send, or skip).
  `mode: auto` sends only to published addresses, on weekdays within your send window, up to `daily_cap`, at
  most once per company per 90 days, with one follow-up, and it stops on any reply or bounce.
- Guessed addresses are never emailed. They bounce, and bounces push your real applications into spam.

## Token use

`jobpilot usage` shows AI calls, tokens and the list-price cost per day. The prompts were cut with
measurements on real calls: one-turn JSON, boilerplate stripped from postings, short outputs, no wasted cache
writes. A scored job costs about $0.02 at list price. Daily budgets cap everything.

## Auto-apply safety

Submitting job applications for you is a big responsibility, so it is gated:

1. **`auto_apply.mode: shadow` (default)**: forms are filled and screenshotted but **never submitted**.
   Check the screenshots in the dashboard.
2. **`mode: live`**: submits only when **all** of these are true:
   - the AI score is ≥ `auto_apply.min_score`
   - the tailored resume passed the fact-check
   - every required question has an answer
   - no CAPTCHA appears
   - the posting is still open
   - today's total is under `daily_cap`

   The first `shadow_runs_per_ats` applications on each ATS are still test runs.
3. If the result is unclear, the application goes to **Needs you** with a screenshot. It is **never** retried
   automatically, so you can't apply twice.
4. **Kill switch:** `jobpilot pause` stops all submitting at once; `jobpilot resume` turns it back on.

LinkedIn, Indeed, Glassdoor and similar boards are never auto-filled, because their terms forbid it. Workday, iCIMS, Taleo and ADP aren't either, because they need an account for each employer. Those jobs appear in **Ready to apply** with your tailored documents.

## Privacy

- Everything personal lives in `~/jobpilot-data/` (profile, resume, database, documents, logs),
  **outside** the repo. `.gitignore` blocks those files too.
- `python scripts/privacy_check.py` scans the repo for emails, phone numbers, home paths, keys and
  personal files. Run it before every push (it is also part of the test suite).
- The dashboard listens on `127.0.0.1` only, checks the Host header and requires a per-session token for
  every change.
- Job postings are treated as untrusted input. AI prompts isolate them, and prompt-injection
  attempts are flagged.

## Development

```bash
pip install -e ".[dev]" && pytest      # unit + local-form end-to-end tests (no real employer is contacted)
```

`PLAN.md` holds the design: verified facts, the risk table (what can go wrong and the guard
for each) and the build phases.

## Credits

- **[career-ops](https://github.com/career-ops-hq/career-ops)** (MIT): ATS board registry, scanners
  and JD fetcher. JobPilot calls it as an external tool, with its own data directory.
- **[JobSpy](https://github.com/speedyapply/JobSpy)** (MIT): Indeed scraping.
- Job data APIs: [RemoteOK](https://remoteok.com) (please link back to them when you show their jobs),
  [Remotive](https://remotive.com), [Himalayas](https://himalayas.app), [Jobicy](https://jobicy.com),
  [HN Algolia](https://hn.algolia.com/api). Respect each provider's terms. JobPilot keeps request rates low.

## License

MIT. See [LICENSE](LICENSE). This software comes with no warranty. You are responsible for the
applications sent in your name. Read the screenshots before switching to live mode.
