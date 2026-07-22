from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from app.scrapers.base import RawJob
from app.services.deepseek_job_evaluator import JobFitEvaluation
from app.services.fresh_report_service import (
    cosine_similarity,
    embed_texts_cached,
    load_material_profile,
    text_hash,
)
from app.services.theirstack_jobs import make_review_excerpt, sort_review_jobs


@dataclass
class EmbeddedRawJob:
    job: RawJob
    similarity: float | None
    score: float | None


@dataclass
class ReviewedJob:
    job: RawJob
    embedding_similarity: float | None
    embedding_score: float | None
    llm: JobFitEvaluation | None


def salary_level_hint(job: RawJob) -> str | None:
    salary_max = job.salary_max
    salary_min = job.salary_min
    if salary_max is None and salary_min is None:
        return None
    peak = salary_max or salary_min or 0
    floor = salary_min or salary_max or 0
    if peak >= 180000:
        level = "likely senior/staff compensation"
    elif peak >= 140000:
        level = "possibly mid/senior compensation"
    elif peak >= 105000:
        level = "possibly mid-level compensation"
    else:
        level = "entry/junior-compatible compensation"
    return f"{level}: {floor:,}-{peak:,} {job.salary_currency or ''}".strip()


def experience_years_penalty(min_years_required: int | None, max_allowed_years: int) -> float:
    if min_years_required is None or min_years_required <= max_allowed_years:
        return 0.0
    gap = min_years_required - max_allowed_years
    if gap == 1:
        return 6.0
    if gap == 2:
        return 12.0
    return min(35.0, 12.0 + ((gap - 2) * 8.0))


def evaluation_by_url(evaluations: list[JobFitEvaluation]) -> dict[str, JobFitEvaluation]:
    return {evaluation.job.source_url: evaluation for evaluation in evaluations}


def embedding_by_url(embedded: list[EmbeddedRawJob]) -> dict[str, EmbeddedRawJob]:
    return {item.job.source_url: item for item in embedded}


def combine_reviews(
    jobs: list[RawJob],
    embedded: list[EmbeddedRawJob],
    evaluations: list[JobFitEvaluation],
) -> list[ReviewedJob]:
    embedding_lookup = embedding_by_url(embedded)
    evaluation_lookup = evaluation_by_url(evaluations)
    combined = []
    for job in sort_review_jobs(jobs):
        embedding = embedding_lookup.get(job.source_url)
        combined.append(
            ReviewedJob(
                job=job,
                embedding_similarity=embedding.similarity if embedding else None,
                embedding_score=embedding.score if embedding else None,
                llm=evaluation_lookup.get(job.source_url),
            )
        )
    return combined


def sort_by_embedding(items: list[ReviewedJob]) -> list[ReviewedJob]:
    return sorted(
        items,
        key=lambda item: (
            -(item.embedding_score if item.embedding_score is not None else -1),
            -(item.llm.fit_score if item.llm and item.llm.fit_score is not None else -1),
        ),
    )


def sort_by_llm(items: list[ReviewedJob]) -> list[ReviewedJob]:
    action_rank = {"apply": 0, "review": 1, "reach": 2, "skip": 3}
    return sorted(
        items,
        key=lambda item: (
            action_rank.get(item.llm.recommended_action if item.llm else "review", 1),
            -(item.llm.fit_score if item.llm and item.llm.fit_score is not None else -1),
            -(item.embedding_score if item.embedding_score is not None else -1),
        ),
    )


def score_raw_jobs_with_embeddings(
    jobs: list[RawJob],
    config: dict,
    repo_root: Path,
) -> list[EmbeddedRawJob]:
    profile = load_material_profile(config, repo_root)
    if not profile.text.strip() or not jobs:
        return [EmbeddedRawJob(job=job, similarity=None, score=None) for job in jobs]

    embedding_config = config.get("embeddings", {})
    model_name = str(embedding_config.get("model") or "sentence-transformers/all-MiniLM-L6-v2")
    profile_text = profile.text[:12000]
    profile_key = f"profile:{text_hash(profile_text)}"
    items = [(profile_key, profile_text)]
    for job in jobs:
        job_text = f"{job.title}\n{job.company}\n{job.location or ''}\n{(job.description or '')[:12000]}"
        items.append((f"raw-job:{text_hash(job.source_url + job_text)}", job_text))

    embeddings = embed_texts_cached(repo_root, model_name, items)
    profile_embedding = embeddings.get(profile_key)
    if not profile_embedding:
        return [EmbeddedRawJob(job=job, similarity=None, score=None) for job in jobs]

    scored = []
    max_allowed_years = int(config.get("experience", {}).get("hard_max_years") or 4)
    for job in jobs:
        job_text = f"{job.title}\n{job.company}\n{job.location or ''}\n{(job.description or '')[:12000]}"
        job_key = f"raw-job:{text_hash(job.source_url + job_text)}"
        job_embedding = embeddings.get(job_key)
        if not job_embedding:
            scored.append(EmbeddedRawJob(job=job, similarity=None, score=None))
            continue
        similarity = cosine_similarity(profile_embedding, job_embedding)
        normalized = max(0.0, min(1.0, (similarity + 1.0) / 2.0))
        penalty = experience_years_penalty(job.min_years_required, max_allowed_years)
        scored.append(
            EmbeddedRawJob(
                job=job,
                similarity=round(similarity, 3),
                score=round(max(0.0, (normalized * 100) - penalty), 1),
            )
        )
    return scored


def render_reviewed_jobs_markdown(
    title: str,
    items: list[ReviewedJob],
    *,
    max_results: int | None = None,
    note: str = "",
) -> str:
    selected = items[:max(1, max_results)] if max_results is not None else items
    lines = [
        f"# {title}",
        "",
        f"Generated: {datetime.now().strftime('%Y-%m-%d %H:%M')}",
        f"Results: {len(selected)}",
        "",
    ]
    if note:
        lines.extend([note, ""])
    if not selected:
        lines.append("No jobs found.")
        return "\n".join(lines)

    for index, item in enumerate(selected, start=1):
        job = item.job
        lines.extend(
            [
                f"## {index}. {job.title} - {job.company}",
                f"Location: {job.location or 'Unknown'}",
                f"Posted: {job.posted_date.isoformat() if job.posted_date else 'Unknown'}",
                f"Link: {job.source_url}",
            ]
        )
        if job.salary_min is not None or job.salary_max is not None:
            pieces = [
                f"{job.salary_min:,}" if job.salary_min is not None else "?",
                f"{job.salary_max:,}" if job.salary_max is not None else "?",
            ]
            lines.append(f"Salary: {'-'.join(pieces)} {job.salary_currency or ''}".strip())
        hint = salary_level_hint(job)
        if hint:
            lines.append(f"Salary level hint: {hint}")
        if job.min_years_required is not None:
            lines.append(f"Minimum years required: {job.min_years_required}")
        if item.embedding_score is not None:
            lines.append(f"Embedding score: {item.embedding_score}/100")
        if item.embedding_similarity is not None:
            lines.append(f"Embedding similarity: {item.embedding_similarity:.3f}")
        if item.llm:
            llm = item.llm
            score = llm.fit_score if llm.fit_score is not None else "unevaluated"
            lines.extend(
                [
                    f"DeepSeek fit score: {score}",
                    f"DeepSeek tier: {llm.tier}",
                    f"DeepSeek action: {llm.recommended_action}",
                    f"DeepSeek confidence: {llm.confidence}",
                ]
            )
            if llm.best_resume:
                lines.append(f"Suggested resume: {llm.best_resume}")
            if llm.dealbreaker:
                lines.append("Dealbreaker: true")
            if llm.why:
                lines.extend(["", "DeepSeek why:"])
                lines.extend(f"- {reason}" for reason in llm.why)
            if llm.watchouts:
                lines.extend(["", "DeepSeek watchouts:"])
                lines.extend(f"- {watchout}" for watchout in llm.watchouts)
            if llm.missing_evidence:
                lines.extend(["", "Missing evidence:"])
                lines.extend(f"- {evidence}" for evidence in llm.missing_evidence)
            if llm.error:
                lines.extend(["", f"DeepSeek error: {llm.error}"])
        excerpt = make_review_excerpt(job.description)
        if excerpt:
            lines.extend(["", "JD excerpt:", f"> {excerpt}"])
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"
