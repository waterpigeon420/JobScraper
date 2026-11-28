from __future__ import annotations

import json
import math
import re
import hashlib
import tomllib
import csv
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.job import Job


EARLY_CAREER_TERMS = [
    "new grad",
    "new graduate",
    "recent graduate",
    "early career",
    "entry level",
    "entry-level",
    "junior",
    "university graduate",
    "0-2 years",
    "0 to 2 years",
    "1-2 years",
    "1 to 2 years",
    "1-3 years",
    "1 to 3 years",
]

SENIOR_TERMS = [
    "sr",
    "sr.",
    "senior",
    "staff",
    "principal",
    "lead engineer",
    "engineering manager",
    "manager, software",
    "architect",
]

TOKEN_STOPWORDS = {
    "about",
    "across",
    "after",
    "again",
    "against",
    "all",
    "also",
    "and",
    "any",
    "are",
    "been",
    "before",
    "being",
    "between",
    "both",
    "but",
    "can",
    "company",
    "could",
    "each",
    "from",
    "have",
    "into",
    "more",
    "most",
    "not",
    "our",
    "over",
    "role",
    "than",
    "that",
    "the",
    "their",
    "them",
    "there",
    "these",
    "they",
    "this",
    "through",
    "using",
    "was",
    "were",
    "what",
    "when",
    "where",
    "which",
    "while",
    "will",
    "with",
    "work",
    "would",
    "you",
    "your",
}

DEFAULT_CONFIG: dict[str, Any] = {
    "freshness_window_hours": 24,
    "backup_window_hours": 48,
    "max_results": 10,
    "min_results_before_backup": 10,
    "reach_results": 2,
    "exclude_previously_shown": True,
    "materials": {"paths": [], "resume_paths": [], "context_paths": []},
    "search_overrides": {"additional_roles": []},
    "roles": {"primary": [], "secondary": [], "reach": []},
    "experience": {
        "prefer": EARLY_CAREER_TERMS,
        "exclude": SENIOR_TERMS + ["5+ years", "7+ years", "10+ years"],
        "max_reach_years": 4,
        "hard_max_years": 4,
    },
    "locations": {
        "preferred": [
            "Toronto",
            "Greater Toronto Area",
            "Mississauga",
            "Remote Canada",
            "Remote",
            "Canada",
        ],
        "exclude": ["US citizens only", "security clearance", "active clearance"],
    },
    "keywords": {"positive": [], "negative": []},
    "exclusions": {
        "phrases": [
            "commission only",
            "unpaid",
            "sales development",
            "cold calling",
            "requires clearance",
            "recruiting agency",
        ]
    },
    "embeddings": {
        "enabled": False,
        "model": "sentence-transformers/all-MiniLM-L6-v2",
        "candidate_limit": 40,
        "score_weight": 12,
    },
    "planner": {"model": "deepseek-v4-flash"},
    "theirstack": {
        "run_credit_budget": 30,
        "posted_at_max_age_days": 14,
        "roles": [],
        "country_codes": ["CA", "US"],
        "location_patterns": [],
        "remote": None,
        "technology_keywords": [],
        "property_exists_and": ["final_url"],
        "job_description_pattern_not": [
            r"(?i)\b(?:[5-9]|[1-9][0-9])\+?\s*(?:years|yrs)\b",
            r"(?i)\b(?:[5-9]|[1-9][0-9])\s+or\s+more\s+(?:years|yrs)\b",
            r"(?i)\b(?:five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty)\s*(?:\+|or\s+more)?\s*(?:years|yrs)\b",
        ],
        "blocked_title_terms": ["sr", "sr.", "senior", "staff", "principal", "lead", "manager", "architect", "director"],
        "blocked_domains": [],
    },
}


SOURCE_QUALITY = {"TheirStack": 1.05}


def source_quality_for(source_name: str) -> float:
    return SOURCE_QUALITY.get(source_name, 0.55)


@dataclass
class MaterialDocument:
    name: str
    is_resume: bool
    text: str


@dataclass
class MaterialProfile:
    text: str
    tokens: set[str]
    resume_tokens: dict[str, set[str]]
    # Deduplicated, size-bounded text for LLM prompts (see build_llm_profile_text).
    llm_text: str = ""
    documents: list[MaterialDocument] = field(default_factory=list)


@dataclass
class FreshJobMatch:
    job: Job
    score: float
    tier: str
    freshness_label: str
    freshness_age_hours: float | None
    freshness_source: str
    suggested_resume: str | None
    reasons: list[str]
    concerns: list[str]
    jd_excerpt: str
    embedding_similarity: float | None = None


def find_repo_root(start: Path | None = None) -> Path:
    current = (start or Path.cwd()).resolve()
    for path in [current, *current.parents]:
        if (path / "backend").exists() and (path / "data").exists():
            return path
    return current


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def load_report_config(config_path: Path | None) -> dict[str, Any]:
    if not config_path:
        return DEFAULT_CONFIG
    with config_path.open("rb") as f:
        user_config = tomllib.load(f)
    return deep_merge(DEFAULT_CONFIG, user_config)


def tokenize(text: str) -> set[str]:
    return {
        token
        for token in re.findall(r"[a-zA-Z][a-zA-Z0-9+#.-]{1,}", text.lower())
        if len(token) > 2 and token not in TOKEN_STOPWORDS
    }


def flatten_terms(values: Any) -> list[str]:
    if not values:
        return []
    if isinstance(values, str):
        return [values]
    if isinstance(values, list):
        return [str(item) for item in values]
    return []


def _merge_unique_terms(*groups: list[str]) -> list[str]:
    merged: list[str] = []
    seen: set[str] = set()
    for group in groups:
        for term in group:
            cleaned = str(term).strip()
            key = cleaned.lower()
            if not cleaned or key in seen:
                continue
            seen.add(key)
            merged.append(cleaned)
    return merged


def resolve_paths(paths: list[str], repo_root: Path) -> list[Path]:
    resolved = []
    for raw_path in paths:
        path = Path(raw_path)
        if not path.is_absolute():
            path = repo_root / path
        if path.exists():
            resolved.append(path)
        else:
            print(f"Warning: material file not found, skipping: {raw_path}")
    return resolved


def read_material(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        try:
            import pdfplumber

            with pdfplumber.open(path) as pdf:
                return "\n".join(page.extract_text() or "" for page in pdf.pages)
        except Exception:
            return ""
    if suffix in {".txt", ".md"}:
        return path.read_text(encoding="utf-8", errors="ignore")
    return ""


def load_material_profile(config: dict[str, Any], repo_root: Path) -> MaterialProfile:
    materials_config = config.get("materials", {})
    legacy_paths = resolve_paths(flatten_terms(materials_config.get("paths")), repo_root)
    resume_paths = resolve_paths(flatten_terms(materials_config.get("resume_paths")), repo_root)
    context_paths = resolve_paths(flatten_terms(materials_config.get("context_paths")), repo_root)
    paths = list(dict.fromkeys([*resume_paths, *context_paths, *legacy_paths]))
    resume_path_set = set(resume_paths)
    if not resume_path_set:
        non_resume_names = ("transcript", "project", "coursework", "notes", "writing")
        resume_path_set = {
            path
            for path in legacy_paths
            if path.suffix.lower() == ".pdf"
            and not any(marker in path.name.lower() for marker in non_resume_names)
        }
    resume_tokens: dict[str, set[str]] = {}
    chunks = []
    documents: list[MaterialDocument] = []
    for path in paths:
        text = read_material(path)
        if not text.strip():
            print(f"Warning: no readable text in material file: {path.name}")
            continue
        chunks.append(f"DOCUMENT: {path.name}\n{text}")
        is_resume = path in resume_path_set
        documents.append(MaterialDocument(name=path.name, is_resume=is_resume, text=text))
        if is_resume:
            resume_tokens[path.name] = tokenize(text)
    full_text = "\n\n".join(chunks)
    return MaterialProfile(
        text=full_text,
        tokens=tokenize(full_text),
        resume_tokens=resume_tokens,
        llm_text=build_llm_profile_text(documents, materials_config),
        documents=documents,
    )


BULLET_CHARS = "-*•·●▪◦"
CID_GLYPH = re.compile(r"\(cid:\d+\)")


def clean_pdf_text(text: str) -> str:
    """Remove pdfplumber glyph placeholders like '(cid:21)'."""
    return CID_GLYPH.sub("-", text)


def split_resume_items(text: str) -> list[str]:
    """Rejoin PDF-wrapped lines into whole bullets or headings."""
    items: list[str] = []
    for raw in clean_pdf_text(text).splitlines():
        line = raw.strip()
        if not line:
            continue
        starts_bullet = line[0] in BULLET_CHARS
        # Continuation lines of a wrapped bullet start lowercase or with punctuation.
        continues = bool(items) and not starts_bullet and (line[0].islower() or line[0] in ",.;:)&/")
        if continues:
            items[-1] = f"{items[-1]} {line}"
        else:
            items.append(line)
    return items


def _dedup_key(item: str) -> str:
    item = item.lstrip(BULLET_CHARS + " ")
    # Drop all whitespace: some PDFs lose inter-word spaces.
    return re.sub(r"[^a-z0-9+#]", "", item.lower())


def _trigrams(key: str) -> set[str]:
    return {key[i : i + 3] for i in range(max(1, len(key) - 2))}


def _is_near_duplicate(key: str, seen: list[tuple[str, set[str]]], threshold: float) -> bool:
    from difflib import SequenceMatcher

    grams = _trigrams(key)
    for other, other_grams in seen:
        if not other or abs(len(key) - len(other)) > max(len(key), len(other)) * (1 - threshold):
            continue
        # Cheap prefilter: reworded near-duplicates share many trigrams.
        overlap = len(grams & other_grams) / max(1, min(len(grams), len(other_grams)))
        if overlap < threshold * 0.8:
            continue
        matcher = SequenceMatcher(None, key, other, autojunk=False)
        if matcher.real_quick_ratio() >= threshold and matcher.quick_ratio() >= threshold and matcher.ratio() >= threshold:
            return True
    return False


def build_llm_profile_text(documents: list[MaterialDocument], materials_config: dict[str, Any]) -> str:
    """Build a compact candidate profile that fits in an LLM prompt.

    Context documents (notes, transcript, papers) come first, each capped at a
    configurable length. The first resume is included in full; later resumes
    contribute only bullets that are not near-duplicates of earlier ones,
    since tailored variants mostly reword the same bullets.
    """
    default_limit = int(materials_config.get("max_context_chars", 20000))
    limits = {str(k): int(v) for k, v in (materials_config.get("context_char_limits") or {}).items()}
    threshold = float(materials_config.get("resume_dedup_similarity", 0.6))

    sections: list[str] = []
    for doc in documents:
        if doc.is_resume:
            continue
        limit = limits.get(doc.name, default_limit)
        text = clean_pdf_text(doc.text).strip()
        if len(text) > limit:
            text = text[:limit].rstrip() + "\n[...truncated]"
        sections.append(f"CONTEXT DOCUMENT: {doc.name}\n{text}")

    seen: list[tuple[str, set[str]]] = []
    first_resume = True
    for doc in documents:
        if not doc.is_resume:
            continue
        kept: list[str] = []
        for item in split_resume_items(doc.text):
            key = _dedup_key(item)
            if len(key) < 4 or _is_near_duplicate(key, seen, threshold):
                continue
            seen.append((key, _trigrams(key)))
            kept.append(item)
        if first_resume:
            sections.append(f"BASE RESUME: {doc.name}\n" + "\n".join(kept))
            first_resume = False
        elif kept:
            sections.append(
                f"RESUME VARIANT: {doc.name} (only content not in earlier resumes)\n" + "\n".join(kept)
            )
        else:
            sections.append(f"RESUME VARIANT: {doc.name} (no content beyond earlier resumes)")

    return "\n\n".join(sections)


def term_matches(text: str, term: str) -> bool:
    cleaned = term.strip()
    if not cleaned:
        return False
    pattern = rf"(?<![a-zA-Z0-9]){re.escape(cleaned)}(?![a-zA-Z0-9])"
    return re.search(pattern, text, flags=re.IGNORECASE) is not None


def text_contains_any(text: str, terms: list[str]) -> list[str]:
    return [term for term in terms if term_matches(text, term)]


def extract_year_requirements(text: str) -> list[int]:
    years = []
    patterns = [
        r"(\d+)\+?\s*(?:years|yrs)",
        r"(\d+)\s*-\s*(\d+)\s*(?:years|yrs)",
        r"(\d+)\s*to\s*(\d+)\s*(?:years|yrs)",
    ]
    for pattern in patterns:
        for match in re.finditer(pattern, text.lower()):
            nums = [int(group) for group in match.groups() if group and group.isdigit()]
            if nums:
                years.append(max(nums))
    return years


def extract_min_year_requirements(text: str) -> list[int]:
    years = []
    matched_spans = []
    patterns = [
        r"(\d+)\s*-\s*(\d+)\s*(?:years|yrs)",
        r"(\d+)\s*to\s*(\d+)\s*(?:years|yrs)",
        r"(\d+)\+?\s*(?:years|yrs)",
    ]
    for pattern in patterns:
        for match in re.finditer(pattern, text.lower()):
            span = match.span()
            if any(span[0] < existing[1] and existing[0] < span[1] for existing in matched_spans):
                continue
            nums = [int(group) for group in match.groups() if group and group.isdigit()]
            if nums:
                years.append(min(nums))
                matched_spans.append(span)
    return years


def experience_years_penalty(min_years_required: int | None, max_allowed_years: int) -> float:
    if min_years_required is None or min_years_required <= max_allowed_years:
        return 0.0
    gap = min_years_required - max_allowed_years
    if gap == 1:
        return 6.0
    if gap == 2:
        return 12.0
    return min(35.0, 12.0 + ((gap - 2) * 8.0))


def senior_role_signals(title: str, description: str, excluded_terms: list[str]) -> list[str]:
    title_hits = text_contains_any(title, excluded_terms)
    role_phrases = [
        "senior software engineer",
        "senior developer",
        "senior data engineer",
        "senior machine learning engineer",
        "staff software engineer",
        "staff engineer",
        "principal software engineer",
        "principal engineer",
        "lead software engineer",
        "lead developer",
        "engineering manager",
        "software architect",
    ]
    description_hits = text_contains_any(description[:2500], role_phrases)
    return list(dict.fromkeys([*title_hits, *description_hits]))


def freshness_for_job(job: Job, now: datetime) -> tuple[float | None, str, str]:
    if job.posted_date:
        posted_date = ensure_aware(job.posted_date)
        age = (now - posted_date).total_seconds() / 3600
        if age >= 0:
            source = "posted_date"
        else:
            return None, "unknown", "Freshness unknown"
    elif job.first_seen:
        first_seen = ensure_aware(job.first_seen)
        age = (now - first_seen).total_seconds() / 3600
        if age >= 0:
            source = "first_seen"
        else:
            return None, "unknown", "Freshness unknown"
    else:
        return None, "unknown", "Freshness unknown"
    label_source = "posted" if source == "posted_date" else "first seen"
    if age < 1:
        return age, source, f"{label_source} under 1h ago"
    return age, source, f"{label_source} {round(age)}h ago"


def ensure_aware(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def score_job(
    job: Job,
    config: dict[str, Any],
    profile: MaterialProfile,
    now: datetime,
) -> FreshJobMatch:
    title = job.title or ""
    company = job.company or ""
    location = job.location or ""
    description = job.description_text or ""
    job_text = f"{title}\n{company}\n{location}\n{description}"
    job_tokens = tokenize(job_text)

    primary_roles = flatten_terms(config.get("roles", {}).get("primary"))
    secondary_roles = flatten_terms(config.get("roles", {}).get("secondary"))
    reach_roles = flatten_terms(config.get("roles", {}).get("reach"))
    preferred_locations = flatten_terms(config.get("locations", {}).get("preferred"))
    excluded_locations = flatten_terms(config.get("locations", {}).get("exclude"))
    preferred_exp = flatten_terms(config.get("experience", {}).get("prefer"))
    excluded_exp = _merge_unique_terms(
        SENIOR_TERMS,
        flatten_terms(config.get("experience", {}).get("exclude")),
        flatten_terms(config.get("theirstack", {}).get("blocked_title_terms")),
    )
    positive_keywords = flatten_terms(config.get("keywords", {}).get("positive"))
    negative_keywords = flatten_terms(config.get("keywords", {}).get("negative"))

    role_hits = (
        text_contains_any(job_text, primary_roles),
        text_contains_any(job_text, secondary_roles),
        text_contains_any(job_text, reach_roles),
    )
    exp_hits = text_contains_any(job_text, preferred_exp)
    senior_hits = senior_role_signals(title, description, excluded_exp)
    positive_hits = text_contains_any(job_text, positive_keywords)
    negative_hits = text_contains_any(job_text, negative_keywords)
    location_hits = text_contains_any(f"{location}\n{description[:1500]}", preferred_locations)
    location_exclusions = text_contains_any(job_text, excluded_locations)

    years = extract_min_year_requirements(job_text)
    min_years_required = max(years) if years else None
    max_years_required = min_years_required
    max_reach_years = int(config.get("experience", {}).get("max_reach_years", 4))
    hard_max_years = int(config.get("experience", {}).get("hard_max_years", max_reach_years))
    hard_disqualified = bool(senior_hits)

    overlap = sorted(job_tokens & profile.tokens)
    source_quality = source_quality_for(job.source_name)
    age_hours, freshness_source, freshness_label = freshness_for_job(job, now)

    freshness_score = 0.35
    if age_hours is not None:
        freshness_score = max(0.0, 1.0 - min(age_hours, 48) / 48)

    role_score = 0.0
    if role_hits[0]:
        role_score = 1.0
    elif role_hits[1]:
        role_score = 0.75
    elif role_hits[2]:
        role_score = 0.55
    elif text_contains_any(title, ["engineer", "developer"]):
        role_score = 0.45

    experience_score = 0.55
    if exp_hits:
        experience_score = 1.0
    if max_years_required is not None:
        if max_years_required <= 2:
            experience_score = max(experience_score, 1.0)
        elif max_years_required <= max_reach_years:
            experience_score = min(experience_score, 0.6)
        else:
            experience_score = 0.1
    if senior_hits:
        experience_score = min(experience_score, 0.2)

    skill_score = min(1.0, (len(overlap) / 18) + (len(positive_hits) * 0.06))
    if not profile.tokens and positive_hits:
        skill_score = min(1.0, len(positive_hits) / 6)

    location_score = 0.35
    if location_hits:
        location_score = 1.0
    elif "remote" in location.lower() or "remote" in description[:1000].lower():
        location_score = 0.85
    if location_exclusions:
        location_score = 0.0

    weighted = (
        experience_score * 25
        + role_score * 25
        + skill_score * 20
        + location_score * 15
        + freshness_score * 10
        + source_quality * 5
    )

    penalty = 0.0
    if negative_hits:
        penalty += min(20.0, 8.0 * len(negative_hits))
    penalty += experience_years_penalty(min_years_required, hard_max_years)
    if senior_hits:
        penalty += 18.0
    if location_exclusions:
        penalty += 25.0

    score = max(0.0, min(100.0, weighted - penalty))
    if hard_disqualified:
        score = 0.0

    tier = "Reach"
    if score >= 78 and experience_score >= 0.7:
        tier = "Apply Now"
    elif score >= 62:
        tier = "Good Fit"

    reasons = []
    if exp_hits:
        reasons.append(f"early-career signal: {', '.join(exp_hits[:2])}")
    if role_hits[0] or role_hits[1] or role_hits[2]:
        all_role_hits = [*role_hits[0], *role_hits[1], *role_hits[2]]
        reasons.append(f"role match: {', '.join(all_role_hits[:2])}")
    if positive_hits:
        reasons.append(f"keyword match: {', '.join(positive_hits[:4])}")
    if overlap:
        reasons.append(f"profile overlap: {', '.join(overlap[:6])}")
    if location_hits:
        reasons.append(f"location match: {', '.join(location_hits[:2])}")
    if source_quality >= 0.9:
        reasons.append("official ATS/company source")
    if not reasons:
        reasons.append("fresh relevant engineering posting")

    concerns = []
    if max_years_required and max_years_required > hard_max_years:
        concerns.append(f"experience reach: asks for at least {max_years_required} years")
    elif max_years_required and max_years_required > max_reach_years:
        concerns.append(f"asks for up to {max_years_required} years of experience")
    elif max_years_required and max_years_required > 2:
        concerns.append(f"experience requirement may be a reach: {max_years_required} years")
    if senior_hits:
        concerns.append(f"hard reject: senior role signal: {', '.join(senior_hits[:2])}")
    if negative_hits:
        concerns.append(f"negative signal: {', '.join(negative_hits[:2])}")
    if location_exclusions:
        concerns.append(f"location/work authorization concern: {', '.join(location_exclusions[:2])}")
    if not job.posted_date:
        concerns.append("source did not expose a posted date; using first_seen")

    suggested_resume = choose_resume(profile.resume_tokens, job_tokens)
    excerpt = make_excerpt(description)

    return FreshJobMatch(
        job=job,
        score=round(score, 1),
        tier=tier,
        freshness_label=freshness_label,
        freshness_age_hours=age_hours,
        freshness_source=freshness_source,
        suggested_resume=suggested_resume,
        reasons=reasons[:4],
        concerns=concerns[:3],
        jd_excerpt=excerpt,
    )


def choose_resume(resume_tokens: dict[str, set[str]], job_tokens: set[str]) -> str | None:
    if not resume_tokens:
        return None
    best_name = None
    best_score = -math.inf
    for name, tokens in resume_tokens.items():
        score = len(tokens & job_tokens)
        if score > best_score:
            best_name = name
            best_score = score
    return best_name


def make_excerpt(description: str, limit: int = 360) -> str:
    text = re.sub(r"\s+", " ", description or "").strip()
    if len(text) <= limit:
        return text
    return text[: limit - 3].rstrip() + "..."


def cache_path(repo_root: Path) -> Path:
    return repo_root / "data" / "cache" / "embeddings.json"


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="ignore")).hexdigest()


def load_embedding_cache(repo_root: Path) -> dict[str, Any]:
    path = cache_path(repo_root)
    if not path.exists():
        return {"items": {}}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {"items": {}}


def save_embedding_cache(repo_root: Path, cache: dict[str, Any]) -> None:
    path = cache_path(repo_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cache), encoding="utf-8")


def cosine_similarity(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if not norm_a or not norm_b:
        return 0.0
    return dot / (norm_a * norm_b)


def embedding_device() -> str:
    """Choose the configured embedding device without requiring CUDA."""
    from app.config import get_settings

    configured_device = get_settings().embedding_device.strip().lower() or "auto"
    if configured_device == "cpu":
        return "cpu"

    try:
        import torch

        if torch.cuda.is_available():
            return "cuda" if configured_device == "auto" else configured_device
    except ImportError:
        pass

    # A CUDA wheel can still be installed on a machine without an accessible
    # NVIDIA driver. CPU fallback keeps the scout usable in that situation.
    return "cpu"


def embed_texts_cached(
    repo_root: Path,
    model_name: str,
    items: list[tuple[str, str]],
) -> dict[str, list[float]]:
    cache = load_embedding_cache(repo_root)
    cache.setdefault("items", {})
    embeddings: dict[str, list[float]] = {}
    missing_keys = []
    missing_texts = []

    for key, text in items:
        entry = cache["items"].get(key)
        if entry and entry.get("model") == model_name:
            embeddings[key] = entry["embedding"]
        else:
            missing_keys.append(key)
            missing_texts.append(text)

    if missing_texts:
        from sentence_transformers import SentenceTransformer
        from app.config import get_settings

        settings = get_settings()
        device = embedding_device()
        print(f"Embedding inference: model={model_name}, device={device}")
        model = SentenceTransformer(
            model_name,
            device=device,
            token=settings.hf_token or None,
        )
        vectors = model.encode(
            missing_texts,
            batch_size=settings.embedding_batch_size,
            convert_to_numpy=True,
            show_progress_bar=False,
        ).tolist()
        for key, vector in zip(missing_keys, vectors):
            cache["items"][key] = {"model": model_name, "embedding": vector}
            embeddings[key] = vector
        save_embedding_cache(repo_root, cache)

    return embeddings


# all-MiniLM-L6-v2 truncates input at 256 word pieces (~1000 chars), so every
# embedded chunk stays well under that.
EMBED_CHUNK_CHARS = 600

BOILERPLATE_PATTERNS = re.compile(
    r"equal opportunity|equal employment|accommodation|disabilit|benefits|dental|pension|"
    r"paid time off|vacation|salary range|base salary|compensation|perks|wellness|"
    r"background check|privacy (?:policy|notice)|e-verify|affirmative action|"
    r"we are an? .{0,30}employer|applicants? (?:will|must)|by applying",
    re.IGNORECASE,
)


def _pack(pieces: list[str], limit: int = EMBED_CHUNK_CHARS) -> list[str]:
    chunks: list[str] = []
    current = ""
    for piece in pieces:
        piece = piece.strip()
        if not piece:
            continue
        while len(piece) > limit:
            if current:
                chunks.append(current)
                current = ""
            chunks.append(piece[:limit])
            piece = piece[limit:]
        if current and len(current) + 1 + len(piece) > limit:
            chunks.append(current)
            current = piece
        else:
            current = f"{current} {piece}".strip()
    if current:
        chunks.append(current)
    return chunks


def profile_embedding_chunks(profile: MaterialProfile) -> list[str]:
    """Chunk the deduplicated LLM profile, keeping chunks inside one document."""
    source = profile.llm_text or profile.text
    chunks: list[str] = []
    for section in re.split(r"\n\s*\n", source):
        lines = section.splitlines()
        if lines and re.match(r"^(CONTEXT DOCUMENT|BASE RESUME|RESUME VARIANT|DOCUMENT):", lines[0]):
            lines = lines[1:]
        chunks.extend(_pack(lines))
    return [chunk for chunk in chunks if len(chunk) >= 40]


def job_embedding_chunks(description: str) -> list[str]:
    """Split a job description into substantive chunks, dropping boilerplate."""
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", description or "")  # markdown images, incl. base64
    text = re.sub(r"https?://\S+", " ", text)
    text = re.sub(r"[*#_`]+", " ", text)
    pieces = re.split(r"(?<=[.!?;])\s+|\s+-\s+|\s+•\s+", text)
    chunks = _pack(pieces)
    substantive = [chunk for chunk in chunks if len(chunk) >= 60 and not BOILERPLATE_PATTERNS.search(chunk)]
    return substantive or chunks[:1]


def chunked_similarity(
    job_chunks: list[str],
    profile_chunks: list[str],
    embeddings: dict[str, list[float]],
    top_fraction: float = 0.6,
) -> float | None:
    """For each job chunk, find its best-matching profile chunk; average the best ones.

    Averaging only the top fraction keeps unfiltered company-intro chunks from
    diluting the score while still rewarding coverage of many requirements.
    """
    import numpy as np

    job_vectors = [embeddings[chunk_key(c)] for c in job_chunks if chunk_key(c) in embeddings]
    profile_vectors = [embeddings[chunk_key(c)] for c in profile_chunks if chunk_key(c) in embeddings]
    if not job_vectors or not profile_vectors:
        return None
    jobs = np.asarray(job_vectors, dtype=float)
    profile = np.asarray(profile_vectors, dtype=float)
    jobs /= np.linalg.norm(jobs, axis=1, keepdims=True).clip(min=1e-9)
    profile /= np.linalg.norm(profile, axis=1, keepdims=True).clip(min=1e-9)
    best = np.sort((jobs @ profile.T).max(axis=1))[::-1]
    keep = max(min(3, len(best)), math.ceil(len(best) * top_fraction))
    return float(best[:keep].mean())


def normalize_similarity(similarity: float, embedding_config: dict[str, Any]) -> float:
    """Map chunked similarity onto 0..1 using a fixed, configurable range.

    Chunked MiniLM similarities for real jobs land roughly in 0.3-0.65, so the
    old (sim + 1) / 2 mapping compressed every job into a ~2-point band.
    """
    floor = float(embedding_config.get("similarity_floor", 0.35))
    ceiling = float(embedding_config.get("similarity_ceiling", 0.65))
    if ceiling <= floor:
        return max(0.0, min(1.0, (similarity + 1.0) / 2.0))
    return max(0.0, min(1.0, (similarity - floor) / (ceiling - floor)))


def chunk_key(chunk: str) -> str:
    return f"chunk:{text_hash(chunk)}"


def embed_profile_and_jobs(
    repo_root: Path,
    model_name: str,
    profile: MaterialProfile,
    descriptions: list[str],
) -> tuple[list[str], list[list[str]], dict[str, list[float]]]:
    profile_chunks = profile_embedding_chunks(profile)
    job_chunks = [job_embedding_chunks(description) for description in descriptions]
    unique: dict[str, str] = {}
    for chunk in [*profile_chunks, *(c for chunks in job_chunks for c in chunks)]:
        unique.setdefault(chunk_key(chunk), chunk)
    embeddings = embed_texts_cached(repo_root, model_name, list(unique.items()))
    return profile_chunks, job_chunks, embeddings


def apply_embedding_scores(
    matches: list[FreshJobMatch],
    profile: MaterialProfile,
    config: dict[str, Any],
    repo_root: Path,
) -> list[FreshJobMatch]:
    if not profile.text.strip() or not matches:
        return matches

    embedding_config = config.get("embeddings", {})
    model_name = str(embedding_config.get("model") or "sentence-transformers/all-MiniLM-L6-v2")
    candidate_limit = int(embedding_config.get("candidate_limit", 40))
    score_weight = float(embedding_config.get("score_weight", 12))

    candidates = sorted(matches, key=lambda match: match.score, reverse=True)[:candidate_limit]
    profile_chunks, job_chunks, embeddings = embed_profile_and_jobs(
        repo_root,
        model_name,
        profile,
        [match.job.description_text or "" for match in candidates],
    )

    boosted_by_id: dict[Any, FreshJobMatch] = {}
    for match, chunks in zip(candidates, job_chunks):
        job = match.job
        similarity = chunked_similarity(chunks, profile_chunks, embeddings)
        if similarity is None:
            continue
        match.embedding_similarity = round(similarity, 3)
        normalized = normalize_similarity(similarity, embedding_config)
        match.score = round(max(0.0, min(100.0, match.score + normalized * score_weight)), 1)
        match.reasons = [f"semantic fit: {match.embedding_similarity:.3f}", *match.reasons][:5]
        boosted_by_id[job.id] = match

    updated = [boosted_by_id.get(match.job.id, match) for match in matches]
    updated.sort(key=lambda match: match.score, reverse=True)
    return updated


async def fetch_fresh_jobs(
    db: AsyncSession,
    config: dict[str, Any],
    now: datetime,
    include_backup: bool,
) -> list[Job]:
    window_hours = int(config.get("freshness_window_hours", 24))
    cutoff = now - timedelta(hours=window_hours)
    query = select(Job).where(
        Job.is_active == True,
        or_(
            Job.posted_date >= cutoff,
            and_(Job.posted_date.is_(None), Job.first_seen >= cutoff),
        ),
    )
    result = await db.execute(query.order_by(Job.first_seen.desc()))
    jobs = list(result.scalars().all())

    min_results = int(config.get("min_results_before_backup", 10))
    if include_backup and len(jobs) < min_results:
        backup_hours = int(config.get("backup_window_hours", 48))
        backup_cutoff = now - timedelta(hours=backup_hours)
        backup_query = select(Job).where(
            Job.is_active == True,
            or_(
                Job.posted_date >= backup_cutoff,
                and_(Job.posted_date.is_(None), Job.first_seen >= backup_cutoff),
            ),
        )
        backup_result = await db.execute(backup_query.order_by(Job.first_seen.desc()))
        seen = {job.id for job in jobs}
        jobs.extend(job for job in backup_result.scalars().all() if job.id not in seen)

    return jobs


def history_path(repo_root: Path) -> Path:
    return repo_root / "data" / "reports" / "shown_jobs.json"


def load_shown_job_ids(repo_root: Path) -> set[str]:
    path = history_path(repo_root)
    if not path.exists():
        return set()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return {str(item) for item in data.get("shown_job_ids", [])}
    except Exception:
        return set()


def mark_jobs_shown(repo_root: Path, matches: list[FreshJobMatch]) -> None:
    path = history_path(repo_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    shown = load_shown_job_ids(repo_root)
    shown.update(str(match.job.id) for match in matches)
    payload = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "shown_job_ids": sorted(shown),
    }
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def rank_matches(
    matches: list[FreshJobMatch],
    max_results: int,
    reach_results: int,
) -> list[FreshJobMatch]:
    non_reach = [match for match in matches if match.tier != "Reach"]
    reach = [match for match in matches if match.tier == "Reach"]
    non_reach.sort(key=lambda match: match.score, reverse=True)
    reach.sort(key=lambda match: match.score, reverse=True)

    non_reach_limit = max(0, max_results - reach_results)
    selected = non_reach[:non_reach_limit]
    selected.extend(reach[: max_results - len(selected)])

    if len(selected) < max_results:
        selected_ids = {match.job.id for match in selected}
        remaining = [match for match in matches if match.job.id not in selected_ids]
        remaining.sort(key=lambda match: match.score, reverse=True)
        selected.extend(remaining[: max_results - len(selected)])

    selected.sort(key=lambda match: match.score, reverse=True)
    return selected[:max_results]


async def build_fresh_report(
    db: AsyncSession,
    config: dict[str, Any],
    repo_root: Path,
    include_backup: bool = True,
    exclude_previously_shown: bool | None = None,
    use_embeddings: bool | None = None,
) -> list[FreshJobMatch]:
    now = datetime.now(timezone.utc)
    profile = load_material_profile(config, repo_root)
    jobs = await fetch_fresh_jobs(db, config, now, include_backup=include_backup)

    shown_ids = load_shown_job_ids(repo_root)
    if exclude_previously_shown is None:
        exclude_previously_shown = bool(config.get("exclude_previously_shown", True))
    if exclude_previously_shown:
        jobs = [job for job in jobs if str(job.id) not in shown_ids]

    matches = [score_job(job, config, profile, now) for job in jobs]
    matches = [match for match in matches if match.score > 0]
    matches.sort(key=lambda match: match.score, reverse=True)

    if use_embeddings is None:
        use_embeddings = bool(config.get("embeddings", {}).get("enabled", False))
    if use_embeddings:
        matches = apply_embedding_scores(matches, profile, config, repo_root)

    max_results = int(config.get("max_results", 10))
    reach_results = int(config.get("reach_results", 2))
    ranked = rank_matches(
        matches,
        max_results=max_results,
        reach_results=reach_results,
    )

    return ranked


def render_markdown_report(matches: list[FreshJobMatch], config: dict[str, Any]) -> str:
    now_local = datetime.now().strftime("%Y-%m-%d %H:%M")
    lines = [
        "# Fresh Job Matches",
        "",
        f"Generated: {now_local}",
        f"Freshness window: {config.get('freshness_window_hours', 24)}h",
        f"Results: {len(matches)}",
        "",
    ]
    if not matches:
        lines.extend([
            "No fresh matches found for the current filters.",
            "",
            "Try running with backup enabled, widening locations, or scraping more sources first.",
        ])
        return "\n".join(lines)

    for idx, match in enumerate(matches, start=1):
        job = match.job
        lines.extend(
            [
                f"## {idx}. {job.title} - {job.company}",
                f"Score: {match.score}/100",
                f"Tier: {match.tier}",
                f"Freshness: {match.freshness_label} ({match.freshness_source})",
                f"Location: {job.location or 'Unknown'}",
                f"Source: {job.source_name}",
                f"Link: {job.source_url}",
            ]
        )
        if match.suggested_resume:
            lines.append(f"Suggested resume: {match.suggested_resume}")
        if match.embedding_similarity is not None:
            lines.append(f"Embedding similarity: {match.embedding_similarity:.3f}")
        lines.extend(["", "Why this matched:"])
        lines.extend(f"- {reason}" for reason in match.reasons)
        if match.concerns:
            lines.extend(["", "Watchouts:"])
            lines.extend(f"- {concern}" for concern in match.concerns)
        if match.jd_excerpt:
            lines.extend(["", "JD excerpt:", f"> {match.jd_excerpt}"])
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def write_scored_jobs_csv(path: Path, matches: list[FreshJobMatch]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = [
        "rank",
        "score",
        "tier",
        "title",
        "company",
        "location",
        "posted_date",
        "freshness",
        "source_name",
        "source_url",
        "embedding_similarity",
        "suggested_resume",
        "match_reasons",
        "watchouts",
        "description_excerpt",
    ]
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for rank, match in enumerate(matches, start=1):
            job = match.job
            writer.writerow(
                {
                    "rank": rank,
                    "score": match.score,
                    "tier": match.tier,
                    "title": job.title,
                    "company": job.company,
                    "location": job.location or "",
                    "posted_date": job.posted_date.isoformat() if job.posted_date else "",
                    "freshness": match.freshness_label,
                    "source_name": job.source_name,
                    "source_url": job.source_url,
                    "embedding_similarity": (
                        f"{match.embedding_similarity:.4f}"
                        if match.embedding_similarity is not None
                        else ""
                    ),
                    "suggested_resume": match.suggested_resume or "",
                    "match_reasons": " | ".join(match.reasons),
                    "watchouts": " | ".join(match.concerns),
                    "description_excerpt": match.jd_excerpt,
                }
            )
