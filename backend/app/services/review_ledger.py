from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.review import JobEvaluation, JobLead, JobUserState, ScoutRun, ScoutRunJob
from app.scrapers.base import RawJob
from app.services.job_review_reports import ReviewedJob, salary_level_hint


@dataclass(frozen=True)
class ScoutRunOptions:
    jobs_requested: int
    provider_records: int
    raw_jobs_count: int
    filtered_jobs_count: int
    url_mode: str = "union"
    company_mode: str = "boost"
    freshness_days: int | None = None
    include_seen: bool = False
    company_names: list[str] | None = None
    company_domains: list[str] | None = None
    discard_report: dict[str, Any] | None = None


def job_source_key(job: RawJob) -> str:
    if job.provider_job_id:
        return f"{job.source_name}:id:{job.provider_job_id}"
    identity = "|".join(
        [
            job.final_url or "",
            job.provider_source_url or "",
            job.source_url,
            job.company.strip().lower(),
            job.title.strip().lower(),
            job.location.strip().lower() if job.location else "",
        ]
    )
    return f"{job.source_name}:hash:{hashlib.sha256(identity.encode('utf-8')).hexdigest()}"


async def persist_scout_run(
    session: AsyncSession,
    *,
    started_at: datetime,
    reviewed_jobs: list[ReviewedJob],
    query_plan: dict[str, Any],
    output_paths: dict[str, str],
    options: ScoutRunOptions,
) -> ScoutRun:
    run = ScoutRun(
        started_at=started_at,
        finished_at=datetime.now(timezone.utc),
        status="success",
        jobs_requested=options.jobs_requested,
        provider_records=options.provider_records,
        raw_jobs_count=options.raw_jobs_count,
        filtered_jobs_count=options.filtered_jobs_count,
        url_mode=options.url_mode,
        company_mode=options.company_mode,
        freshness_days=options.freshness_days,
        include_seen=options.include_seen,
        company_names=options.company_names or [],
        company_domains=options.company_domains or [],
        query_plan=query_plan,
        output_paths=output_paths,
        discard_report=options.discard_report or {},
    )
    async with session.begin():
        session.add(run)
        await session.flush()
        for position, item in enumerate(reviewed_jobs, start=1):
            job = await upsert_job_lead(session, item.job)
            await session.flush()
            session.add(ScoutRunJob(run_id=run.id, job_lead_id=job.id, position=position))
            session.add(
                JobEvaluation(
                    run_id=run.id,
                    job_lead_id=job.id,
                    embedding_score=item.embedding_score,
                    embedding_similarity=item.embedding_similarity,
                    deepseek_score=item.llm.fit_score if item.llm else None,
                    deepseek_tier=item.llm.tier if item.llm else None,
                    deepseek_action=item.llm.recommended_action if item.llm else None,
                    deepseek_confidence=item.llm.confidence if item.llm else None,
                    suggested_resume=item.llm.best_resume if item.llm else None,
                    why=item.llm.why if item.llm else [],
                    watchouts=item.llm.watchouts if item.llm else [],
                    missing_evidence=item.llm.missing_evidence if item.llm else [],
                    dealbreaker=item.llm.dealbreaker if item.llm else False,
                    error=item.llm.error if item.llm else None,
                )
            )
        await session.flush()
    return run


async def upsert_job_lead(session: AsyncSession, job: RawJob) -> JobLead:
    source_key = job_source_key(job)
    existing = await session.scalar(select(JobLead).where(JobLead.source_key == source_key))
    now = datetime.now(timezone.utc)
    if existing:
        existing.title = job.title
        existing.company = job.company
        existing.location = job.location
        existing.description_text = job.description
        existing.source_name = job.source_name
        existing.selected_url = job.source_url
        existing.selected_url_type = job.selected_url_type
        existing.final_url = job.final_url
        existing.source_url = job.provider_source_url
        existing.provider_url = job.provider_url
        existing.salary_min = job.salary_min
        existing.salary_max = job.salary_max
        existing.salary_currency = job.salary_currency
        existing.salary_level_hint = salary_level_hint(job)
        existing.min_years_required = job.min_years_required
        existing.posted_date = job.posted_date
        existing.tags = job.tags
        existing.last_seen = now
        existing.is_active = True
        await ensure_user_state(session, existing)
        return existing

    lead = JobLead(
        source_key=source_key,
        provider_job_id=job.provider_job_id,
        title=job.title,
        company=job.company,
        location=job.location,
        description_text=job.description,
        source_name=job.source_name,
        selected_url=job.source_url,
        selected_url_type=job.selected_url_type,
        final_url=job.final_url,
        source_url=job.provider_source_url,
        provider_url=job.provider_url,
        salary_min=job.salary_min,
        salary_max=job.salary_max,
        salary_currency=job.salary_currency,
        salary_level_hint=salary_level_hint(job),
        min_years_required=job.min_years_required,
        posted_date=job.posted_date,
        tags=job.tags,
        first_seen=now,
        last_seen=now,
        is_active=True,
    )
    session.add(lead)
    await session.flush()
    await ensure_user_state(session, lead)
    return lead


async def ensure_user_state(session: AsyncSession, lead: JobLead) -> JobUserState:
    state = await session.scalar(select(JobUserState).where(JobUserState.job_lead_id == lead.id))
    if state:
        return state
    state = JobUserState(job_lead_id=lead.id, action_status="not_applied", result_status="none", notes="")
    session.add(state)
    return state


def paths_payload(paths: dict[str, Path]) -> dict[str, str]:
    return {key: str(value) for key, value in paths.items() if value}
