from __future__ import annotations

import csv
import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

from app.config import get_settings
from app.scrapers.base import RawJob
from app.services.fresh_report_service import MaterialProfile, load_material_profile
from app.services.theirstack_jobs import make_review_excerpt, sort_review_jobs


PROMPT_VERSION = "deepseek-job-evaluator-v2"


@dataclass
class JobFitEvaluation:
    job: RawJob
    fit_score: int | None
    tier: str
    recommended_action: str
    best_resume: str | None
    why: list[str]
    watchouts: list[str]
    missing_evidence: list[str]
    dealbreaker: bool
    confidence: str
    cached: bool = False
    error: str | None = None


def evaluator_cache_path(repo_root: Path) -> Path:
    return repo_root / "data" / "cache" / "deepseek_job_evaluations.json"


def stable_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="ignore")).hexdigest()


def material_hash(profile: MaterialProfile) -> str:
    return stable_hash(profile.llm_text or profile.text)


def job_hash(job: RawJob) -> str:
    identity = "\n".join(
        [
            job.source_url,
            job.title,
            job.company,
            job.location or "",
            (job.description or "")[:20000],
        ]
    )
    return stable_hash(identity)


def evaluation_cache_key(job: RawJob, profile: MaterialProfile, model: str) -> str:
    return ":".join([PROMPT_VERSION, model, material_hash(profile), job_hash(job)])


def load_evaluation_cache(repo_root: Path) -> dict[str, Any]:
    path = evaluator_cache_path(repo_root)
    if not path.exists():
        return {"items": {}}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {"items": {}}
    if not isinstance(payload, dict):
        return {"items": {}}
    payload.setdefault("items", {})
    return payload


def save_evaluation_cache(repo_root: Path, cache: dict[str, Any]) -> None:
    path = evaluator_cache_path(repo_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cache, indent=2, ensure_ascii=True), encoding="utf-8")


def _strings(values: Any, maximum: int = 8) -> list[str]:
    if not isinstance(values, list):
        return []
    result: list[str] = []
    for value in values:
        text = str(value).strip()
        if text:
            result.append(text[:240])
        if len(result) >= maximum:
            break
    return result


def _bounded_score(value: Any) -> int | None:
    try:
        return max(0, min(100, int(round(float(value)))))
    except (TypeError, ValueError):
        return None


def _parse_json_response(raw: str) -> dict[str, Any]:
    text = raw.strip()
    if "```" in text:
        text = text.split("```", 1)[1]
        if text.startswith("json"):
            text = text[4:]
        text = text.split("```", 1)[0]
    payload = json.loads(text.strip())
    if not isinstance(payload, dict):
        raise ValueError("Job evaluation must be a JSON object.")
    return payload


async def _deepseek_json_chat(
    prompt: str,
    *,
    model: str,
    api_key: str,
    api_base: str,
) -> dict[str, Any]:
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "stream": False,
        "response_format": {"type": "json_object"},
    }
    async with httpx.AsyncClient(timeout=120) as client:
        response = await client.post(
            f"{api_base.rstrip('/')}/chat/completions",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json=payload,
        )
    try:
        response.raise_for_status()
    except httpx.HTTPStatusError as exc:
        raise RuntimeError(
            f"DeepSeek HTTP {response.status_code} for /chat/completions: {response.text[:1000]}"
        ) from exc
    data = response.json()
    try:
        content = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise RuntimeError(f"DeepSeek response did not contain chat message content: {data}") from exc
    if not isinstance(content, str):
        raise RuntimeError(f"DeepSeek chat message content was not text: {data}")
    return _parse_json_response(content)


def sanitize_evaluation(job: RawJob, raw: dict[str, Any], cached: bool = False) -> JobFitEvaluation:
    action = str(raw.get("recommended_action") or "review").strip().lower().replace(" ", "_")
    if action not in {"apply", "review", "reach", "skip"}:
        action = "review"
    tier = str(raw.get("tier") or action).strip().lower().replace(" ", "_")
    if tier not in {"strong_fit", "good_fit", "reasonable_fit", "reach", "skip"}:
        tier = "reasonable_fit" if action in {"apply", "review"} else action
    confidence = str(raw.get("confidence") or "medium").strip().lower()
    if confidence not in {"low", "medium", "high"}:
        confidence = "medium"
    return JobFitEvaluation(
        job=job,
        fit_score=_bounded_score(raw.get("fit_score")),
        tier=tier,
        recommended_action=action,
        best_resume=str(raw.get("best_resume") or "").strip() or None,
        why=_strings(raw.get("why"), maximum=6),
        watchouts=_strings(raw.get("watchouts"), maximum=6),
        missing_evidence=_strings(raw.get("missing_evidence"), maximum=5),
        dealbreaker=bool(raw.get("dealbreaker", False)),
        confidence=confidence,
        cached=cached,
    )


def failed_evaluation(job: RawJob, error: Exception) -> JobFitEvaluation:
    return JobFitEvaluation(
        job=job,
        fit_score=None,
        tier="unevaluated",
        recommended_action="review",
        best_resume=None,
        why=[],
        watchouts=[],
        missing_evidence=[],
        dealbreaker=False,
        confidence="low",
        error=str(error) or repr(error),
    )


def build_evaluation_prompt(job: RawJob, profile: MaterialProfile, config: dict[str, Any]) -> str:
    hard_constraints = {
        "experience": config.get("experience", {}),
        "locations": config.get("locations", {}),
        "exclusions": config.get("exclusions", {}),
    }
    resume_names = sorted(profile.resume_tokens)
    salary_context = {
        "salary_min": job.salary_min,
        "salary_max": job.salary_max,
        "salary_currency": job.salary_currency,
        "interpretation_note": (
            "If salary is high for the market, treat it as a possible seniority clue and mention it in watchouts. "
            "Do not reject solely because salary is high."
        ),
    }
    return f"""
Evaluate this real job posting against the candidate's provided materials.

Rules:
- Return only valid JSON.
- Do not invent experience, education, skills, or job facts.
- Base the decision only on the candidate materials and the job text.
- Be useful for a manual job-search workflow: identify fit, watchouts, and
  whether the user should apply, review manually, treat as reach, or skip.
- A senior role, impossible work authorization requirement, closed role, or
  clear location mismatch can be marked as skip, but do not hide the job.
- Use salary range, when present, as an additional seniority clue. High
  compensation may indicate a more senior role even if the title does not say
  senior. Mention that in watchouts, but do not mark it as a dealbreaker by
  itself.
- If evidence is missing, put it in missing_evidence instead of assuming.
- Prefer concise, concrete reasons over generic praise.

JSON shape:
{{
  "fit_score": 0,
  "tier": "strong_fit | good_fit | reasonable_fit | reach | skip",
  "recommended_action": "apply | review | reach | skip",
  "best_resume": "one of {resume_names}, or null",
  "why": ["specific evidence-backed fit reason"],
  "watchouts": ["specific concern from the job text or hard constraints"],
  "missing_evidence": ["candidate evidence not found but useful for this role"],
  "dealbreaker": false,
  "confidence": "low | medium | high"
}}

Human hard constraints:
{json.dumps(hard_constraints, ensure_ascii=True)}

Candidate materials:
{profile.llm_text or profile.text[:14000]}

Job:
Title: {job.title}
Company: {job.company}
Location: {job.location or "Unknown"}
Posted date: {job.posted_date.isoformat() if job.posted_date else "Unknown"}
Source URL: {job.source_url}
Salary context:
{json.dumps(salary_context, ensure_ascii=True)}
Description:
{(job.description or "")[:9000]}
""".strip()


async def evaluate_jobs_with_deepseek(
    jobs: list[RawJob],
    config: dict[str, Any],
    repo_root: Path,
    *,
    limit: int | None = None,
) -> list[JobFitEvaluation]:
    settings = get_settings()
    if not settings.deepseek_api_key:
        raise ValueError("DEEPSEEK_API_KEY must be set for DeepSeek job evaluation.")

    evaluator_config = config.get("llm_evaluator", {})
    model = str(
        evaluator_config.get("model")
        or config.get("planner", {}).get("model")
        or config.get("deepseek", {}).get("model")
        or "deepseek-v4-flash"
    )
    selected = sort_review_jobs(jobs)
    if limit is None:
        limit = len(selected)
    selected = selected[: max(1, limit)]

    profile = load_material_profile(config, repo_root)
    cache = load_evaluation_cache(repo_root)
    cache.setdefault("items", {})
    results: list[JobFitEvaluation] = []
    dirty = False

    for job in selected:
        key = evaluation_cache_key(job, profile, model)
        cached = cache["items"].get(key)
        if isinstance(cached, dict):
            results.append(sanitize_evaluation(job, cached.get("evaluation", cached), cached=True))
            continue
        try:
            raw = await _deepseek_json_chat(
                build_evaluation_prompt(job, profile, config),
                model=model,
                api_key=settings.deepseek_api_key,
                api_base=settings.deepseek_api_base,
            )
            evaluation = sanitize_evaluation(job, raw, cached=False)
            cache["items"][key] = {
                "created_at": datetime.now().isoformat(),
                "prompt_version": PROMPT_VERSION,
                "model": model,
                "source_url": job.source_url,
                "title": job.title,
                "company": job.company,
                "evaluation": {
                    "fit_score": evaluation.fit_score,
                    "tier": evaluation.tier,
                    "recommended_action": evaluation.recommended_action,
                    "best_resume": evaluation.best_resume,
                    "why": evaluation.why,
                    "watchouts": evaluation.watchouts,
                    "missing_evidence": evaluation.missing_evidence,
                    "dealbreaker": evaluation.dealbreaker,
                    "confidence": evaluation.confidence,
                },
            }
            dirty = True
            results.append(evaluation)
        except Exception as exc:
            results.append(failed_evaluation(job, exc))

    if dirty:
        save_evaluation_cache(repo_root, cache)

    return sort_evaluations(results)


def sort_evaluations(evaluations: list[JobFitEvaluation]) -> list[JobFitEvaluation]:
    action_rank = {"apply": 0, "review": 1, "reach": 2, "skip": 3}
    def posted_timestamp(item: JobFitEvaluation) -> float:
        value = item.job.posted_date
        if not value:
            return 0.0
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.timestamp()

    return sorted(
        evaluations,
        key=lambda item: (
            action_rank.get(item.recommended_action, 1),
            -(item.fit_score if item.fit_score is not None else -1),
            -posted_timestamp(item),
        ),
    )


def write_evaluated_jobs_csv(
    path: Path,
    evaluations: list[JobFitEvaluation],
    max_results: int | None = None,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    selected = evaluations[:max(1, max_results)] if max_results is not None else evaluations
    fieldnames = [
        "rank",
        "fit_score",
        "tier",
        "recommended_action",
        "dealbreaker",
        "confidence",
        "cached",
        "title",
        "company",
        "location",
        "posted_date",
        "source_url",
        "best_resume",
        "why",
        "watchouts",
        "missing_evidence",
        "error",
        "description_excerpt",
    ]
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for rank, evaluation in enumerate(selected, start=1):
            job = evaluation.job
            writer.writerow(
                {
                    "rank": rank,
                    "fit_score": evaluation.fit_score if evaluation.fit_score is not None else "",
                    "tier": evaluation.tier,
                    "recommended_action": evaluation.recommended_action,
                    "dealbreaker": evaluation.dealbreaker,
                    "confidence": evaluation.confidence,
                    "cached": evaluation.cached,
                    "title": job.title,
                    "company": job.company,
                    "location": job.location or "",
                    "posted_date": job.posted_date.isoformat() if job.posted_date else "",
                    "source_url": job.source_url,
                    "best_resume": evaluation.best_resume or "",
                    "why": " | ".join(evaluation.why),
                    "watchouts": " | ".join(evaluation.watchouts),
                    "missing_evidence": " | ".join(evaluation.missing_evidence),
                    "error": evaluation.error or "",
                    "description_excerpt": make_review_excerpt(job.description),
                }
            )


def render_evaluated_markdown(
    evaluations: list[JobFitEvaluation],
    max_results: int | None = None,
) -> str:
    selected = evaluations[:max(1, max_results)] if max_results is not None else evaluations
    lines = [
        "# DeepSeek Job Fit Review",
        "",
        f"Generated: {datetime.now().strftime('%Y-%m-%d %H:%M')}",
        f"Results: {len(selected)}",
        "",
        "These are advisory evaluations of real TheirStack jobs. The manual review files remain the source of truth.",
        "",
    ]
    if not selected:
        lines.append("No jobs were evaluated.")
        return "\n".join(lines)
    for index, evaluation in enumerate(selected, start=1):
        job = evaluation.job
        score = evaluation.fit_score if evaluation.fit_score is not None else "unevaluated"
        lines.extend(
            [
                f"## {index}. {job.title} - {job.company}",
                f"Fit score: {score}",
                f"Tier: {evaluation.tier}",
                f"Action: {evaluation.recommended_action}",
                f"Confidence: {evaluation.confidence}",
                f"Location: {job.location or 'Unknown'}",
                f"Posted: {job.posted_date.isoformat() if job.posted_date else 'Unknown'}",
                f"Link: {job.source_url}",
            ]
        )
        if evaluation.best_resume:
            lines.append(f"Suggested resume: {evaluation.best_resume}")
        if evaluation.cached:
            lines.append("Cached: true")
        if evaluation.dealbreaker:
            lines.append("Dealbreaker: true")
        if evaluation.why:
            lines.extend(["", "Why:"])
            lines.extend(f"- {reason}" for reason in evaluation.why)
        if evaluation.watchouts:
            lines.extend(["", "Watchouts:"])
            lines.extend(f"- {watchout}" for watchout in evaluation.watchouts)
        if evaluation.missing_evidence:
            lines.extend(["", "Missing evidence:"])
            lines.extend(f"- {item}" for item in evaluation.missing_evidence)
        if evaluation.error:
            lines.extend(["", f"Evaluation error: {evaluation.error}"])
        excerpt = make_review_excerpt(job.description)
        if excerpt:
            lines.extend(["", "JD excerpt:", f"> {excerpt}"])
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"
