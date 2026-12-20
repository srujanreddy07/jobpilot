"""Local pre-score, 0..1, zero AI tokens (PLAN R8).

Decides which jobs are worth spending AI budget on. Deliberately simple + explainable:
  0.55 · skill coverage  — share of the JD's recognized skills that you have
  0.20 · title fit       — target title found, and seniority roughly matches
  0.15 · keyword hits    — how many of YOUR profile keywords the JD mentions
  0.10 · freshness       — newer postings get more replies
"""
from __future__ import annotations

import re
from datetime import date
from functools import lru_cache

from .filters import infer_level
from .titles import matches_any

# Recognizable skills. Multi-word first so "machine learning" wins over "learning".
VOCAB = sorted({
    # languages
    "python", "java", "javascript", "typescript", "go", "golang", "rust", "c++", "c#", "ruby", "php",
    "scala", "kotlin", "swift", "objective-c", "sql", "r", "bash", "elixir", "haskell", "dart", "lua",
    # web / backend
    "react", "next.js", "vue", "angular", "svelte", "node.js", "express", "django", "flask", "fastapi",
    "spring", "spring boot", "rails", ".net", "graphql", "rest", "grpc", "html", "css", "tailwind",
    "redux", "webpack", "microservices", "websockets",
    # data / ml
    "postgresql", "postgres", "mysql", "mongodb", "redis", "elasticsearch", "cassandra", "dynamodb",
    "snowflake", "bigquery", "redshift", "databricks", "spark", "kafka", "airflow", "dbt", "hadoop",
    "flink", "pandas", "numpy", "pytorch", "tensorflow", "scikit-learn", "machine learning",
    "deep learning", "nlp", "computer vision", "llm", "llms", "rag", "langchain", "etl", "data pipelines",
    "tableau", "power bi", "looker", "excel", "statistics", "a/b testing",
    # cloud / infra
    "aws", "gcp", "azure", "lambda", "s3", "ec2", "kubernetes", "docker", "terraform", "ansible",
    "helm", "ci/cd", "github actions", "jenkins", "linux", "prometheus", "grafana", "datadog",
    "observability", "serverless", "nginx", "step functions",
    # practice
    "distributed systems", "system design", "api design", "agile", "scrum", "tdd", "unit testing",
    "pytest", "jest", "cypress", "selenium", "security", "oauth", "android", "ios", "react native",
    "flutter", "embedded", "fpga", "blockchain", "solidity",
    # ai engineering
    "generative ai", "genai", "prompt engineering", "fine-tuning", "fine tuning", "lora", "qlora", "peft",
    "embeddings", "vector database", "retrieval-augmented generation", "hugging face", "transformers",
    "openai", "anthropic", "claude", "gemini", "llama", "ai agents", "agentic", "tool calling",
    "function calling", "evals", "llm evaluation", "guardrails", "mlops", "model serving", "playwright",
    "duckdb", "sqlite", "streamlit",
}, key=lambda s: (-len(s), s))

_ALIASES = {"postgres": "postgresql", "golang": "go", "llms": "llm", "node": "node.js",
            "fine tuning": "fine-tuning", "genai": "generative ai", "retrieval-augmented generation": "rag",
            "function calling": "tool calling", "agentic": "ai agents",
            "k8s": "kubernetes", "amazon web services": "aws", "google cloud": "gcp"}


@lru_cache(maxsize=2048)
def _rx(term: str):
    return re.compile(r"(?<![a-z0-9+#.])" + re.escape(term) + r"(?![a-z0-9+#])", re.I)


def extract_skills(text: str) -> set[str]:
    text = text or ""
    found = set()
    for term in VOCAB:
        if len(term) <= 2 and term not in ("go", "r", "c#"):
            continue
        if term in ("go", "r"):
            # too ambiguous in prose; only count when written like a skill ("Go," "Go/", "Golang")
            if re.search(r"(?<![A-Za-z])" + ("Go" if term == "go" else "R") + r"(?=[,/)\s])(?! (to|on|ahead|out|live|after|with|and)\b)", text) \
               and re.search(r"\b(language|languages|stack|experience|proficien)", text, re.I):
                found.add(term)
            continue
        if _rx(term).search(text):
            found.add(_ALIASES.get(term, term))
    return found


def candidate_skills(profile, resume_text: str) -> set[str]:
    skills = extract_skills(resume_text)
    for kw in profile.search.keywords:
        skills |= extract_skills(kw) or {kw.lower()}
    return skills


_YEARS = re.compile(r"(\d{1,2})\s*\+?\s*(?:-\s*\d{1,2}\s*)?(?:years?|yrs?)(?:\s+of)?(?:\s+[\w/-]+){0,4}?\s+(?:experience|exp\b)", re.I)
# Typical minimum years for a title level, when the JD doesn't say.
_LEVEL_YEARS = {"intern": 0, "entry": 0, "mid": 2, "senior": 5, "staff": 8, "manager": 6}


def years_required(text: str) -> int | None:
    """Smallest 'N+ years ... experience' in the JD (the minimum bar), ignoring silly values."""
    vals = [int(m) for m in _YEARS.findall(text or "") if 0 < int(m) <= 20]
    return min(vals) if vals else None


def seniority_factor(job, profile, level: str) -> tuple[float, int | None]:
    have = profile.candidate.years_experience
    need = years_required(job["description"] or "")
    if need is None:
        need = _LEVEL_YEARS.get(level)
    if have is None or need is None:
        return 1.0, need
    gap = need - have
    if gap <= 1:
        return 1.0, need
    return (0.6 if gap <= 3 else 0.3), need


def prescore(job, profile, cand_skills: set[str], today: date | None = None) -> tuple[float, dict]:
    jd = job["description"] or ""
    title = job["title"] or ""
    jd_skills = extract_skills(f"{title}\n{jd}")
    matched = jd_skills & cand_skills
    coverage = len(matched) / max(4, len(jd_skills)) if jd_skills else 0.3   # no JD → neutral-low

    title_fit = 1.0 if matches_any(title, profile.search.titles) else 0.0
    lvl = infer_level(title)
    wanted = profile.search.experience_levels
    if wanted and lvl not in wanted and lvl != "mid":
        title_fit *= 0.4
    elif lvl in ("staff", "manager"):
        title_fit *= 0.7

    kws = [k.lower() for k in profile.search.keywords]
    hits = sum(1 for k in kws if _rx(k).search(jd)) if jd else 0
    kw_score = min(1.0, hits / max(3, len(kws) * 0.5)) if kws else 0.0

    fresh = 0.5
    if job["posted_at"]:
        try:
            age = ((today or date.today()) - date.fromisoformat(job["posted_at"][:10])).days
            fresh = max(0.0, 1 - age / 21)
        except ValueError:
            pass

    senior_f, need = seniority_factor(job, profile, lvl)
    score = (0.55 * coverage + 0.20 * title_fit + 0.15 * kw_score + 0.10 * fresh) * senior_f
    return round(min(1.0, score), 3), {
        "matched": sorted(matched), "missing": sorted(jd_skills - cand_skills)[:15],
        "level": lvl, "coverage": round(coverage, 2), "years_required": need, "seniority_factor": senior_f,
    }
