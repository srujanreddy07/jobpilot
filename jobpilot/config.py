"""Profile/config loading with validation and clear error messages.

Everything user-specific lives in ~/jobpilot-data/profile.yml. Roles are never
hard-coded: `search.titles` is whatever the user wants.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from . import paths


class _Strict(BaseModel):
    # Typos in profile.yml ("titels:") must fail loudly, not be ignored silently.
    model_config = ConfigDict(extra="forbid")


class WorkAuth(_Strict):
    authorized_us: bool | None = None          # legally authorized to work in the US?
    needs_sponsorship: bool | None = None      # now or in future?
    status: str = ""                           # e.g. "F-1 OPT", "US citizen", "Green card" (for "work authorization status" dropdowns)
    # When true, jobs whose description says "no sponsorship" are filtered out.
    filter_no_sponsorship_jobs: bool = False


class StandardAnswers(_Strict):
    """Answers to questions nearly every application asks. Empty/None = ask you once in "Needs you"."""
    salary_expectation: str = ""          # e.g. "$110,000 - $130,000"
    earliest_start: str = ""              # e.g. "2 weeks after an offer"
    willing_to_relocate: bool | None = None
    onsite_ok: bool | None = None         # OK to work on-site / hybrid in the job's location
    over_18: bool | None = True
    how_heard: str = "Company careers page"
    open_source_links: str = ""           # defaults to your GitHub
    gpa: str = ""                         # undergraduate GPA, e.g. "3.6" (empty = ask once)
    report_test_scores: bool = False      # SAT/ACT/GRE: False = answer "N/A" where the form allows it
    ai_written_answers: bool = True       # "Why us?"-style questions answered by AI, fact-checked against your resume
    # Accept legal acknowledgments on your behalf (privacy policy, terms, AI-use policy, "I understand…",
    # arbitration agreements). Off by default: arbitration waives the right to sue in court.
    accept_agreements: bool = False


class Candidate(_Strict):
    name: str
    email: str
    phone: str = ""
    location: str = ""                     # e.g. "Austin, TX"
    linkedin: str = ""
    github: str = ""
    website: str = ""
    resume: str = "resume.md"              # master resume, relative to data dir
    years_experience: float | None = None  # used to down-rank roles far above your level
    work_authorization: WorkAuth = WorkAuth()
    answers: StandardAnswers = StandardAnswers()

    @field_validator("email")
    @classmethod
    def _email(cls, v: str) -> str:
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", v.strip()):
            raise ValueError(f"not a valid email: {v!r}")
        return v.strip()

    def resume_path(self) -> Path:
        p = Path(self.resume).expanduser()
        return p if p.is_absolute() else paths.data_home() / p


class Search(_Strict):
    titles: list[str] = Field(min_length=1)          # positive title keywords (substring, case-insensitive)
    exclude_titles: list[str] = []                    # negative title keywords
    keywords: list[str] = []                          # skills used by local prescore
    country: str = "USA"
    locations: list[str] = ["United States"]          # search locations for keyword boards
    remote: Literal["any", "remote_only", "no_remote"] = "any"
    max_age_days: int = Field(7, ge=1, le=60)
    max_age_days_live_board: int = Field(30, ge=1, le=120)   # YC boards list only open roles
    min_salary: int = Field(0, ge=0)                  # yearly; 0 = don't filter. Jobs without salary pass.
    experience_levels: list[Literal["intern", "entry", "mid", "senior", "staff", "manager"]] = []
    blacklist_companies: list[str] = []
    # Sites JobPilot can submit on its own: their jobs are scored and tailored first.
    prefer_ats: list[str] = ["greenhouse", "lever", "ashby", "workable", "bamboohr"]
    # Free pre-filters (no AI): skip jobs whose description asks for more years than this, and
    # student-only roles (internships for current students, "must return to school").
    max_years_required: int | None = 2
    include_student_roles: bool = False

    @field_validator("titles", "exclude_titles", "keywords", "blacklist_companies")
    @classmethod
    def _clean(cls, v: list[str]) -> list[str]:
        out = [s.strip() for s in v if s and s.strip()]
        return list(dict.fromkeys(out))


class CareerOpsSource(_Strict):
    enabled: bool = True
    path: str = "~/projects/career-ops"
    # Companies to scan every run (careers URLs on Greenhouse/Lever/Ashby/Workday/...).
    companies: list[dict] = []
    # Reverse sweep of every public board in the ATS directories (slow; once a day).
    full_sweep: bool = True
    full_sweep_ats: list[str] = ["greenhouse", "lever", "ashby"]
    timeout_minutes: int = Field(45, ge=1, le=240)

    def resolved_path(self) -> Path:
        return Path(self.path).expanduser()


class JobSpySource(_Strict):
    enabled: bool = True
    # Tested 2026-12-17 from a home IP: Indeed works with descriptions. Glassdoor lists jobs
    # but its pages return 403, so they can't be scored/applied. LinkedIn/ZipRecruiter/Google
    # are blocked. Opt-in only.
    sites: list[Literal["indeed", "glassdoor", "linkedin", "zip_recruiter", "google"]] = ["indeed"]
    results_per_title: int = Field(30, ge=1, le=200)
    timeout_seconds: int = Field(180, ge=10, le=1800)


class YCSource(_Strict):
    enabled: bool = True
    # A YC batch is a funding round: only startups funded this year or later (recent = growing teams).
    min_batch_year: int = Field(2021, ge=2005, le=2100)


class Sources(_Strict):
    careerops: CareerOpsSource = CareerOpsSource()
    jobspy: JobSpySource = JobSpySource()
    remoteok: bool = True
    remotive: bool = True
    arbeitnow: bool = False        # mostly EU jobs; off for US by default
    himalayas: bool = True
    jobicy: bool = True
    hn_whos_hiring: bool = True
    yc: YCSource = YCSource()


class AI(_Strict):
    backend: Literal["claude_cli", "anthropic_api", "ollama", "none"] = "claude_cli"
    score_model: str = "claude-opus-5-5"
    score_effort: Literal["low", "medium", "high"] = "low"
    # Two-stage scoring: a cheap model screens first; only if it scores at least screen_floor does the
    # main score_model score the job. Backtest (30 jobs, 2026-12-20): every job Opus rated 70+ got >= 38
    # from Haiku, so 30 loses none. Empty screen_model = off.
    screen_model: str = "claude-haiku-5-5"
    screen_floor: int = Field(30, ge=0, le=100)
    tailor_model: str = "claude-opus-5-5"
    tailor_effort: Literal["low", "medium", "high"] = "medium"
    ollama_model: str = "llama3.1:8b"
    daily_score_budget: int = Field(40, ge=0, le=1000)
    daily_tailor_budget: int = Field(10, ge=0, le=200)
    min_prescore_for_ai: float = Field(0.15, ge=0, le=1)
    min_score_to_tailor: int = Field(70, ge=0, le=100)
    timeout_seconds: int = Field(120, ge=10, le=900)


class AutoApply(_Strict):
    enabled: bool = True
    # shadow: fill + screenshot, never press submit. live: submit when all gates pass.
    mode: Literal["shadow", "live"] = "shadow"
    shadow_runs_per_ats: int = Field(3, ge=0, le=50)   # live mode still shadows the first N per ATS
    min_score: int = Field(80, ge=0, le=100)
    daily_cap: int = Field(15, ge=0, le=200)
    # "other" = any single-page application form that needs no account (company sites, Workable,
    # BambooHR, Recruitee, …). Login walls, LinkedIn, Indeed, Glassdoor are never auto-filled.
    ats: list[Literal["greenhouse", "lever", "ashby", "other"]] = ["greenhouse", "lever", "ashby", "other"]
    headless: bool = True
    # A site that emails a one-time code before it accepts the application: False = never wait for you,
    # leave it unsent and list it for you to apply yourself (fully automatic). True = wait up to 15 min.
    wait_for_email_code: bool = False


def _hhmm(v: str) -> str:
    m = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", v.strip())
    if not m:
        raise ValueError("time must be HH:MM (24h), e.g. 08:00")
    return f"{int(m.group(1)):02d}:{m.group(2)}"


class Schedule(_Strict):
    enabled: bool = True
    time: str = "08:00"              # full run incl. the slow board sweep
    also_at: list[str] = []          # quick extra runs (no sweep), e.g. ["13:00", "18:00"] — be early to fresh jobs

    @field_validator("time")
    @classmethod
    def _time(cls, v: str) -> str:
        return _hhmm(v)

    @field_validator("also_at")
    @classmethod
    def _also(cls, v: list[str]) -> list[str]:
        return [_hhmm(x) for x in v]


class Email(_Strict):
    """Your mailbox, for reading replies and (optionally) sending outreach. The password is an
    app password kept in the macOS Keychain (`jobpilot email setup`), never in this file."""
    enabled: bool = False
    address: str = ""                # defaults to candidate.email
    imap_host: str = ""              # auto for Gmail / Outlook / iCloud / Yahoo / Fastmail
    smtp_host: str = ""
    smtp_port: int = 0
    lookback_days: int = Field(30, ge=1, le=365)
    ai_classify_unclear: bool = True  # only job-related emails the rules can't classify reach the AI


class Outreach(_Strict):
    enabled: bool = False
    # draft: you approve each email in the dashboard. auto: sent when all gates pass.
    mode: Literal["draft", "auto"] = "draft"
    min_score: int = Field(75, ge=0, le=100)
    daily_cap: int = Field(5, ge=0, le=30)
    only_after_applying: bool = True  # email recruiters about jobs you've already applied to
    follow_up_after_days: int = Field(6, ge=0, le=30)   # one polite follow-up; 0 = never
    company_cooldown_days: int = Field(90, ge=7, le=365)
    send_window: str = "08:30-16:30"  # local time, weekdays only
    attach_resume: bool = True
    hunter_api_key_env: str = "HUNTER_API_KEY"   # optional: hunter.io finds published recruiter emails


class Notify(_Strict):
    macos: bool = True
    min_score: int = Field(75, ge=0, le=100)


class Profile(_Strict):
    candidate: Candidate
    search: Search
    sources: Sources = Sources()
    ai: AI = AI()
    auto_apply: AutoApply = AutoApply()
    schedule: Schedule = Schedule()
    notify: Notify = Notify()
    email: Email = Email()
    outreach: Outreach = Outreach()

    @model_validator(mode="after")
    def _consistency(self) -> "Profile":
        if self.auto_apply.enabled and self.auto_apply.min_score < self.ai.min_score_to_tailor:
            raise ValueError(
                "auto_apply.min_score must be >= ai.min_score_to_tailor "
                "(we only apply with a tailored resume)"
            )
        if self.outreach.enabled and not self.email.enabled:
            raise ValueError("outreach needs email.enabled: true (and `jobpilot email setup`)")
        return self


class ConfigError(Exception):
    pass


def _format_errors(e: ValidationError) -> str:
    lines = []
    for err in e.errors():
        loc = ".".join(str(p) for p in err["loc"]) or "(top level)"
        msg = err["msg"]
        if err["type"] == "extra_forbidden":
            msg = "unknown setting (typo?)"
        lines.append(f"  - {loc}: {msg}")
    return "\n".join(lines)


def load_profile(path: Path | None = None) -> Profile:
    path = path or paths.profile_path()
    if not path.exists():
        raise ConfigError(f"No profile found at {path}. Run: jobpilot init")
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as e:
        raise ConfigError(f"{path} is not valid YAML:\n  {e}") from e
    if not isinstance(raw, dict):
        raise ConfigError(f"{path} must be a YAML mapping")
    try:
        return Profile.model_validate(raw)
    except ValidationError as e:
        raise ConfigError(f"Problems in {path}:\n{_format_errors(e)}") from e
