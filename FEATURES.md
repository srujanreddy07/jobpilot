# JobPilot — features & changelog

A running record of what JobPilot does, how each feature was verified, and what changed.

## Feature list

| Area | Feature | Verified by |
|---|---|---|
| **Find** | career-ops sweep of ~15k Greenhouse/Lever/Ashby boards (daily) | live run |
| | Indeed (JobSpy), RemoteOK, Remotive, Himalayas, Jobicy, HN "Who is hiring" | live scan, 7 sources |
| | Cross-source dedup, keeps the best link (ATS > company site > board) | tests |
| | Fresh postings scored first; optional extra runs (`schedule.also_at`) | tests |
| **Filter** | Titles/exclusions, US location traps (e.g. "Remote – LATAM"), age, salary, level, "no sponsorship" | live + tests |
| **Rank** | Free local pre-score (skills, title, seniority gap) gates which jobs reach the AI | live |
| | AI fit score 0–100 with strengths, gaps, red flags; injection attempts flagged | live |
| **Write** | Tailored resume + cover letter per job, one-page ATS-friendly PDF | live |
| | Fact-checker: no invented skills, numbers, employers or dates (retry, else original resume) | live + tests |
| **Apply** | Fills Greenhouse, Lever, Ashby and any no-account form (Apply buttons, iframes); reads back every field; resolves short links | real forms (shadow) + local tests |
| | Standard answers + resume facts + fact-checked AI answers for open questions → far fewer stops | real forms + tests |
| | Answer bank: answer a form question once, reused everywhere; EEO always declined | tests + real forms |
| | Safety: shadow mode, score/fact/CAPTCHA/liveness gates, daily cap, never double-submits, `pause` | tests |
| **Mail** | Inbox watcher (IMAP, read-only): replies → Interview / Assessment / Rejected / Offer, forward-only | tests |
| | Detects jobs you applied to yourself (e.g. Workday) from the confirmation email | tests |
| | Recruiters who email you → alert + a reply draft for you to approve | tests |
| | Recruiter outreach: published addresses only, fact-checked 70–120-word email, resume attached | live drafts + tests |
| | Outreach brakes: draft mode, daily cap, weekday send window, 90-day company cooldown, one threaded follow-up, stops on any reply/bounce | tests |
| **Run** | `jobpilot run`: inbox → scan → filter → score → tailor → apply → outreach → notify | live |
| | launchd schedule (catches up after sleep), lock file, per-run logs, daily DB backup | live + tests |
| **See** | Local dashboard: jobs, scores, documents, screenshots, Needs-you, Inbox, Outreach, AI usage | screenshots |
| **Cost** | Per-call token + cost log (`jobpilot usage`, dashboard System tab) | live |
| **Privacy** | All data in `~/jobpilot-data`; mail password in Keychain; privacy scanner in tests | tests |

## JobPilot vs. Tsenta (paid auto-apply service)

| | Tsenta | JobPilot |
|---|---|---|
| Price | subscription | free (uses your Claude plan / API / local model) |
| Your data | their servers | your Mac only |
| Job sources | their feed | 7 sources + ~15k company boards, all configurable |
| Honesty check on tailored resumes | — | deterministic fact-checker blocks invented claims |
| See exactly what was submitted | partial | screenshot of every filled form |
| Reply tracking | inbox address they host | reads your own mailbox (read-only) |
| Recruiter outreach | contact finder | published-address finder + fact-checked drafts + follow-up rules |
| Open source / changeable | no | yes (MIT) |

Where Tsenta may still be better: Workday-type sites that need an account per employer, and it runs in the cloud while your Mac sleeps (JobPilot catches up when the Mac wakes).

## Changelog

### 0.3.3 — 2026-12-20: real-world re-test fixes + ATS checks
Re-tested 7 real jobs in test mode (nothing submitted). Before: 0/7 could finish; the main stops were
account portals and questions. Fixed what was a bug; left legal/personal questions for you.
- **Fixed:** "Are you open to working in-person …?" now uses your on-site answer (stopped Anthropic).
- **New:** `work_authorization.status` (e.g. "F-1 OPT") answers "U.S. Work Authorization Status" /
  "Visa status" dropdowns (stopped Benchling). Sponsorship yes/no questions are not affected.
- **Safer option matching:** if more than one option could match an answer (e.g. "F-1 (OPT)" and
  "F-1 OPT STEM extension"), JobPilot now asks you instead of picking the first.
- **Honest reasons:** account portals (Workday, Apple, RippleHire, Infor, Avature, Eightfold…) and
  sign-in walls are named as such instead of "no application form found".
- **New `ats.py`** (ideas from Resume-Matcher / JadeAI, own code): every tailored PDF is read back as
  plain text like an ATS parser (name, email, phone, headings in order, ≥97% of words), and the
  posting's skills are split into covered / have-but-left-out / real gaps (gaps are never added).
  Results go into `factcheck.json`.
- **Skills vocabulary:** added AI-engineering terms (Claude, agents, evals, LoRA/QLoRA, PEFT,
  embeddings, Hugging Face, guardrails, Playwright, DuckDB…) so ranking sees AI roles and skills.
- **New `answers.accept_agreements`** (off by default; you turned it on): accepts privacy-policy,
  terms, AI-use-policy, "I understand…" and arbitration agreements; signature boxes get your full name.
  Normal questions ("Would you accept a salary of…") are never treated as agreements (tests).
- **Status by employer scope:** forms that ask "Can work for any employer / current employer" get the
  right choice from your status (OPT/EAD/citizen → any employer; H-1B → current employer).
- Daily schedule re-enabled at 08:00 (test mode).
- Re-test result: Benchling now fills completely (14 fields, all checked correct); Anthropic and Quora
  wait only on personal questions (Why Anthropic?, interviewed before?, team preferences).
- **Fixed Greenhouse's new dropdowns:** a chosen option shows in a display element, not the input, so
  filled dropdowns were reported "still empty" (8 false stops on Anthropic). Checked on the live page.
- **Company-only answers:** "Why Anthropic?" is saved for Anthropic only and never reused at another
  company; general answers (e.g. interview language) are still reused everywhere.
- **Fixed:** "What is the address from which you plan on working?" got the relocation "Yes"; it now
  gets your city, plus "(open to relocating)" if you are. Payroll/tax/street addresses still ask you.
- Re-test result: **Benchling (14 fields) and Anthropic (20 fields) now fill completely**, every value
  read and checked; Quora parked by your choice.
- **New master resume** (yours, 2026-12-20): adopted word for word (test count updated to 175 at your
  OK); GPA 3.85 added to the profile. Old resume and tailored copies backed up in
  `~/jobpilot-data/backups/before-new-resume-20261220/`.
- **Fixed (found by the new resume):** the phone check compared text, so "555-010-1234" ≠
  "+1 555 010 1234" — now compared by digits; a heading shortened by dropping its "| GPA …" tail no
  longer counts as an invented heading; italic date lines ("*May 2026*") sit on the right again;
  a tighter 9 pt one-page step so the longer resume still fits on one page.
- Checker false alarms fixed: "GPA 8.97 / 10.0" + "2020" read as a phone number; umbrella terms
  ("generative AI", "data pipelines") allowed only when the resume shows LLMs / a pipeline.
- All 10 tailored resumes rebuilt from the new master: all tailored, fact-checked, ATS-clean, 1 page.
- **Resume links:** LinkedIn, GitHub, email and each project name are clickable (dark blue, no
  underline). Links always come from your master resume (`sync_links`), never from the AI.
- **Apply bar raised to 80:** only jobs scoring 80–100 are tailored or applied to (your rule).
- **Email verification codes (Greenhouse):** on a live submit, JobPilot waits up to 15 min for the code
  emailed to you (put it in `~/jobpilot-data/verification_code.txt`, or tell Claude), types it, submits.
  No code in time → nothing is sent, the job is parked.
- **`search.prefer_ats`** (default Greenhouse, Lever, Ashby): jobs JobPilot can submit itself are scored
  and tailored first; Indeed results cut from 30 to 15 per title.
- **`auto_apply.wait_for_email_code: false`** (default): sites that email a code are never waited on —
  left unsent and listed for you, so the daily run is fully automatic.
- **State questions** ("In what state are you located?") answered from your profile location.
- Mode switched to **live** at your request; daily cap 15; only fully-filled 80+ jobs are submitted.
- **Workable + BambooHR:** added to the daily board sweep (21,124 boards checked) and scored first.
  Workable verified on a real form (Kooth): fills completely. Fixes found there: unreadable upload
  labels → the one document upload is the resume (photo uploads skipped); phone widgets that re-format
  the number are compared by digits; "Were you referred by an employee?" → "No".
- **Dashboard:** "To review" split into "Not scored yet" and "Scored (below your bar)".
- **"Select all that apply"** checkboxes: answers like `Python || Power BI || DAX` tick each option,
  matched exactly; if any one doesn't exist on the form, nothing is ticked and it asks you.
- **Current company** is filled only if your latest job says Present (an ended job isn't "current");
  "most recent employer" still gets it.
- Salary expectation set to $80,000 - $100,000 (yours).
- **Salary from the posting:** if the job posts a range, JobPilot asks for $5,000 below its top (never
  below its bottom), read from the salary fields or from text next to pay words in the description;
  no range → your own expectation.
- **Location only when required:** optional location/address/city/ZIP fields are left blank.
- **Free pre-filters (no AI):** jobs asking for more than 2 years, U.S. citizenship / security clearance /
  ITAR (always, whatever your sponsorship answer), or current students only are dropped before scoring.
  Backtest on 115 AI-scored jobs: 24 skipped (avg AI score 31, max 60), **no 70+ job lost** — after fixing 3
  false skips the backtest caught ("…or have completed degree", "2025, 2026, or early 2027 graduate",
  "1.5–2 years" misread as 5). On the 102 unscored jobs: **51 filtered for free** (50% fewer AI calls).
- **Fixed:** the citizenship/clearance filter only ran when needs_sponsorship was true.
- **Two-stage scoring:** Haiku screens first (~$0.001/job vs ~$0.026 Opus); only below 30 is final.
  Backtest: Haiku scored one Opus-82 job at 42 and a 72 at 38, so a 60 cut-off would have lost good jobs;
  30 loses none. Resume links are stripped from AI prompts (fewer tokens).
- **Outreach config added** (auto, 80+, 5/day, before or after applying) — switches on with email.
- **Emailed codes read automatically:** with email connected, JobPilot reads the security code from your
  inbox (read-only, BODY.PEEK: nothing marked read or moved; only mail that arrived after Submit) and
  types it — Greenhouse becomes fully automatic.
- **`jobpilot apply --assist`:** every 80+ job parked on a CAPTCHA/code opens in turn in a visible window,
  fully filled; you solve the check, it confirms the submission.
- **More roles searched:** plain Backend / Full-Stack / Forward-Deployed / Analytics / Product / Research /
  Platform / Python engineer and agent roles were dropped by title (101 seen); 9 came back for scoring, and
  the daily 21k-board sweep now searches them too. Senior/Staff/Lead stay excluded.
- The post-description filter pass now logs what it drops.
- **Outreach safety:** addresses in accommodation / disability / application-help / fraud / privacy sentences
  are never treated as recruiters (2 of 2 "recruiter" addresses found in real 80+ postings were exactly
  that). Guessing company domains was tried and rejected: 3 of 9 guesses were the wrong organization.
- **New source: Y Combinator startups (funded since 2021) that are hiring.** Public YC directory
  (yc-oss `hiring.json`, 1,469 companies) → each company's public Ashby/Greenhouse/Lever board, found
  once a week and cached (562 found; 134 were not in the 21k-board sweep). Live boards list only open roles,
  so they get a 30-day age window instead of 7. First run: 697 matching titles → 24 passed filters →
  2 scored 80+ (Hedge New Grad 88, Tennr 82), both on Ashby = auto-apply.
- **Real skills added to the master resume** (confirmed by you): keyword match across 60+ jobs 48% → 61%;
  re-scoring 33 jobs (60–79) moved 6 to 80+ (The Hartford 78→88, Savage 76→84 …), and 2 went down.
- Tailoring now puts back posting skills from your master resume that the AI dropped.
- Inbox: job adverts and job alerts are no longer counted as interview invites.
- **Apply fixes from the first live round (2026-12-21):** Ashby's submit button (no type=submit) is found;
  JS-rendered forms get up to 12 s to appear; Workable's div-based YES/NO groups are read and clicked;
  cookie banners are declined before clicks; new rules for "full legal name", "how did you first hear",
  "based in the US", "work from our X office", "salary expectations align with the range" (posted range only),
  and background checks (Yes, your choice); number-type salary boxes get digits only.
- **Greenhouse first:** the daily board sweep now reads 30 days of postings (live boards list only open
  roles) instead of 3, and scoring ranks Greenhouse > Lever > Ashby > Workable > BambooHR. Greenhouse's
  bot check is an emailed code (read automatically); the others show puzzles a person must solve.
  Checked: every Greenhouse page loads the same invisible CAPTCHA scripts, so a page can't be pre-screened.
- Tests: 146 → 230, all passing.
- Real-world finding: only 6 of 206 active jobs were on sites JobPilot can fill; the 15k-board sweep
  found 163 jobs over 3 days but most pre-scored low, and the daily schedule was off.

### 0.3.2 — 2026-12-19: one-page PDFs and an AI-focused resume
- **Resume PDFs stay on one page:**
  - Dates sit on the right of each heading, and the text keeps title-then-date order for ATS parsers.
  - A document that spills onto page 2 is re-rendered with slightly tighter type (never below 9.3pt). Page counts
    are read from the PDF itself, with no new dependency.
- **The master resume was rebuilt** from the user's real projects and work, using only measured numbers.
  - Re-scored on the same jobs: Anthropic Applied AI went from 55 to 88, Benchling from 42 to 72,
    GDIT AI Software Engineer from 55 to 70, and Quora from 72 to 82.
  - Jobs scoring 70 or more went from 4 to 10.
- **Profile:** added AI and data-science titles and refreshed the skill keywords.
- **Tests:** 146 pass.

### 0.3.1 — 2026-12-18: safer, more accurate test fills (first run on the real resume)
- **Safety: post-fill audit.** After filling, the form is read again. A required field that is still empty
  sends the job to "Needs you", so a half-filled form can never be marked ready. Before this, Quora's form was
  reported as "11 fields filled, 0 blockers" while 12 required answers were empty.
- **Ashby forms read correctly:**
  - "required" set only by a CSS class
  - radio and checkbox groups with no `<legend>`, whose options are sibling `label[for]` elements
  - Yes/No questions built from `<button aria-pressed>`
- **Dropdowns and dates:**
  - location dropdowns match spelled-out states ("Manchester, NH" picks "Manchester, New Hampshire, United States")
  - date pickers that reformat "May 2026" as 05/01/2026 count as filled
- **Resume facts:** combined labels now work, such as "Discipline/Field of Study" and "Graduation Date or Anticipated
  Graduation Date". A date question gets "May 2026"; a year question gets "2026".
- **Scoring fix:** `willing_to_relocate` and `onsite_ok` now reach the AI, and a posting that doesn't mention
  sponsorship is no longer a red flag. Prompt `score-v3`.
  - Measured on the same 12 jobs: HCA went from 66 to 80, Wiley from 58 to 74, Metal Cutting from 32 to 48.
  - Real blockers stayed low: SpaceX (ITAR) went from 20 to 25, and Honeywell (co-op) stayed at 15.
- **Profile:** non-tech titles (nurse, recruiting, financial) are excluded. The target "New Grad" alone matched them.
- **Tests:** 143 pass, including a local Ashby-like fixture.

### 0.3.0 — 2026-12-17: applies to far more jobs, with fewer stops
- **More sites:** any simple, no-account application form can now be filled (company career pages, Workable,
  BambooHR, Recruitee, Breezy, JazzHR, Teamtailor, …), not just Greenhouse/Lever/Ashby.
  - JobPilot clicks "Apply" when the form is behind a button.
  - It finds forms inside iframes, and opens embedded Greenhouse/Lever/Ashby forms directly.
  - Login walls are detected and the job is sent to you.
- **Sites never auto-filled:** LinkedIn, Indeed, Glassdoor and similar boards (their terms forbid it), and
  Workday, iCIMS, Taleo and ADP (they need an account for each employer).
- **Standard answers** (`candidate.answers`): salary, start date, relocation, on-site, age, how you heard,
  GPA and test scores. Fill them in once and most stops disappear.
- **Facts read from your resume, no AI needed:**
  - school, degree, major and graduation year
  - "worked here before?", which is No unless the company is in your resume
  - security clearance, which is None unless your resume shows one
  - graduate GPA, which is N/A without a graduate degree
- **AI answers to open questions** ("Why us?", "Describe a project…"): one low-effort call per application,
  fact-checked against your resume. An invented claim keeps the job in "Needs you". Factual, legal and
  demographic questions are never answered by AI.
- **"Years of experience with X"** is never filled from your total years; you answer it.
- **Needs you** shows dropdown choices for each question, and only questions that still block a job.
- **Shadow (test) runs** are now counted per website as well as per ATS.
- **Measured on the 7 jobs ready in the database:**
  - before: 0 could be filled without you, and Upstart's site was unsupported
  - after: Upstart blocks on 2 questions (down from 5) and SpaceX on 6 (down from 12)
  - all remaining blockers are one-time answers (LinkedIn, salary, GPA, citizenship) that are then reused

### 0.2.0 — 2026-12-17
- **Mail:** `jobpilot email setup|test|sync|list`. The app password is stored in the macOS Keychain.
- **Inbox watcher:** rules first, AI only for unclear job-related mail. Status moves forward only. Downloads headers first and fetches bodies only for job-related mail.
- **Recruiter outreach:** `jobpilot outreach list|approve|send|skip|run`, plus a dashboard tab to edit, send or skip.
  - Only addresses that are actually published are used: in the posting, on the company site, or Hunter-verified (optional key).
  - Compliance, accommodation and privacy addresses are always excluded.
- **Inbound recruiters:** a reply draft is created. Replies are never sent automatically.
- **Token savings, measured on real calls:**
  - Single-turn JSON instead of CLI `--json-schema`, which added a second turn that repeated the answer: about 60% fewer output tokens.
  - EEO, benefits and "about us" text is stripped from postings: 21% less posting text.
  - Prompt caching is off for one-off postings, since a 1-hour cache write costs 2× input and is never reused.
  - Net result: a scored job costs about $0.019 at list price, down from about $0.035.
- **Usage log:** `jobpilot usage` and an AI usage card in the dashboard.
- **Faster to fresh jobs:** postings from the last 2 days are scored first, and `schedule.also_at` adds extra daily runs.
- **Fixes:** an SMTP error after a successful send can no longer cause a duplicate email.

### 0.1.0 — 2026-12-17
- First release: discovery, filters, pre-score, AI scoring, tailoring with a fact-check, Greenhouse/Lever/Ashby form filling with shadow mode, dashboard, `run` and schedule, and the privacy scanner.
