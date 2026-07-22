from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models.review import JobEvaluation, JobLead, JobUserState, ScoutRun, ScoutRunJob


router = APIRouter()

ACTION_STATUSES = {"not_applied", "applied", "broken_or_deleted"}
RESULT_STATUSES = {"none", "rejected", "ghosted", "interview"}


class StatusUpdate(BaseModel):
    action_status: str | None = None
    result_status: str | None = None
    notes: str | None = None


class JobCard(BaseModel):
    id: uuid.UUID
    title: str
    company: str
    location: str | None
    description_excerpt: str
    selected_url: str
    selected_url_type: str
    final_url: str | None
    source_url: str | None
    provider_url: str | None
    source_name: str
    salary_min: int | None
    salary_max: int | None
    salary_currency: str | None
    salary_level_hint: str | None
    min_years_required: int | None
    posted_date: datetime | None
    first_seen: datetime
    last_seen: datetime
    action_status: str
    result_status: str
    notes: str
    applied_at: datetime | None
    status_updated_at: datetime
    embedding_score: float | None
    embedding_similarity: float | None
    deepseek_score: int | None
    deepseek_tier: str | None
    deepseek_action: str | None
    deepseek_confidence: str | None
    suggested_resume: str | None
    why: list[str] = Field(default_factory=list)
    watchouts: list[str] = Field(default_factory=list)
    missing_evidence: list[str] = Field(default_factory=list)
    dealbreaker: bool = False


class JobListResponse(BaseModel):
    total: int
    limit: int
    offset: int
    items: list[JobCard]


class JobDetail(JobCard):
    description: str
    tags: list[str] = Field(default_factory=list)
    evaluations: list[dict[str, Any]] = Field(default_factory=list)
    runs: list[dict[str, Any]] = Field(default_factory=list)


class RunSummary(BaseModel):
    id: uuid.UUID
    started_at: datetime
    finished_at: datetime | None
    status: str
    jobs_requested: int
    provider_records: int
    raw_jobs_count: int
    filtered_jobs_count: int
    url_mode: str
    company_mode: str
    freshness_days: int | None
    include_seen: bool
    company_names: list[str]
    company_domains: list[str]
    discard_report: dict[str, Any] = Field(default_factory=dict)
    error_message: str | None


def excerpt(text: str, limit: int = 320) -> str:
    clean = " ".join((text or "").split())
    if len(clean) <= limit:
        return clean
    return clean[: limit - 3].rstrip() + "..."


async def latest_evaluation(session: AsyncSession, job_id: uuid.UUID, run_id: uuid.UUID | None = None) -> JobEvaluation | None:
    stmt = select(JobEvaluation).where(JobEvaluation.job_lead_id == job_id)
    if run_id:
        stmt = stmt.where(JobEvaluation.run_id == run_id)
    stmt = stmt.order_by(JobEvaluation.created_at.desc()).limit(1)
    return await session.scalar(stmt)


async def card_from_job(
    session: AsyncSession,
    job: JobLead,
    state: JobUserState,
    run_id: uuid.UUID | None = None,
) -> JobCard:
    evaluation = await latest_evaluation(session, job.id, run_id)
    return JobCard(
        id=job.id,
        title=job.title,
        company=job.company,
        location=job.location,
        description_excerpt=excerpt(job.description_text),
        selected_url=job.selected_url,
        selected_url_type=job.selected_url_type,
        final_url=job.final_url,
        source_url=job.source_url,
        provider_url=job.provider_url,
        source_name=job.source_name,
        salary_min=job.salary_min,
        salary_max=job.salary_max,
        salary_currency=job.salary_currency,
        salary_level_hint=job.salary_level_hint,
        min_years_required=job.min_years_required,
        posted_date=job.posted_date,
        first_seen=job.first_seen,
        last_seen=job.last_seen,
        action_status=state.action_status,
        result_status=state.result_status,
        notes=state.notes or "",
        applied_at=state.applied_at,
        status_updated_at=state.status_updated_at,
        embedding_score=evaluation.embedding_score if evaluation else None,
        embedding_similarity=evaluation.embedding_similarity if evaluation else None,
        deepseek_score=evaluation.deepseek_score if evaluation else None,
        deepseek_tier=evaluation.deepseek_tier if evaluation else None,
        deepseek_action=evaluation.deepseek_action if evaluation else None,
        deepseek_confidence=evaluation.deepseek_confidence if evaluation else None,
        suggested_resume=evaluation.suggested_resume if evaluation else None,
        why=evaluation.why if evaluation else [],
        watchouts=evaluation.watchouts if evaluation else [],
        missing_evidence=evaluation.missing_evidence if evaluation else [],
        dealbreaker=evaluation.dealbreaker if evaluation else False,
    )


def card_passes_score_filters(
    card: JobCard,
    min_deepseek_score: int | None,
    min_embedding_score: float | None,
) -> bool:
    if min_deepseek_score is not None and (card.deepseek_score is None or card.deepseek_score < min_deepseek_score):
        return False
    if min_embedding_score is not None and (
        card.embedding_score is None or card.embedding_score < min_embedding_score
    ):
        return False
    return True


@router.get("/jobs", response_model=JobListResponse)
async def list_jobs(
    db: AsyncSession = Depends(get_db),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    action_status: str | None = None,
    result_status: str | None = None,
    run_id: uuid.UUID | None = None,
    company: str | None = None,
    location: str | None = None,
    url_type: str | None = None,
    has_salary: bool | None = None,
    source: str | None = None,
    min_deepseek_score: int | None = Query(None, ge=0, le=100),
    min_embedding_score: float | None = Query(None, ge=0, le=100),
    include_archived: bool = False,
) -> JobListResponse:
    stmt = select(JobLead, JobUserState).join(JobUserState, JobUserState.job_lead_id == JobLead.id)
    if run_id:
        stmt = stmt.join(ScoutRunJob, ScoutRunJob.job_lead_id == JobLead.id).where(ScoutRunJob.run_id == run_id)
    if action_status:
        stmt = stmt.where(JobUserState.action_status == action_status)
    elif not include_archived:
        stmt = stmt.where(JobUserState.action_status == "not_applied")
    if result_status:
        stmt = stmt.where(JobUserState.result_status == result_status)
    elif not include_archived and not action_status:
        stmt = stmt.where(JobUserState.result_status == "none")
    if company:
        stmt = stmt.where(func.lower(JobLead.company).contains(company.lower()))
    if location:
        stmt = stmt.where(func.lower(JobLead.location).contains(location.lower()))
    if url_type:
        stmt = stmt.where(JobLead.selected_url_type == url_type)
    if source:
        stmt = stmt.where(func.lower(JobLead.source_name).contains(source.lower()))
    if has_salary is True:
        stmt = stmt.where((JobLead.salary_min.is_not(None)) | (JobLead.salary_max.is_not(None)))
    elif has_salary is False:
        stmt = stmt.where((JobLead.salary_min.is_(None)) & (JobLead.salary_max.is_(None)))
    stmt = stmt.order_by(JobLead.posted_date.desc().nullslast(), JobLead.last_seen.desc())
    rows = (await db.execute(stmt)).all()
    cards = []
    for job, state in rows:
        card = await card_from_job(db, job, state, run_id)
        if card_passes_score_filters(card, min_deepseek_score, min_embedding_score):
            cards.append(card)
    return JobListResponse(total=len(cards), limit=limit, offset=offset, items=cards[offset : offset + limit])


@router.get("/jobs/{job_id}", response_model=JobDetail)
async def get_job(job_id: uuid.UUID, db: AsyncSession = Depends(get_db)) -> JobDetail:
    row = (
        await db.execute(
            select(JobLead, JobUserState)
            .join(JobUserState, JobUserState.job_lead_id == JobLead.id)
            .where(JobLead.id == job_id)
        )
    ).first()
    if row is None:
        raise HTTPException(status_code=404, detail="Job not found")
    job, state = row
    card = await card_from_job(db, job, state)
    evaluations = [
        {
            "run_id": item.run_id,
            "embedding_score": item.embedding_score,
            "deepseek_score": item.deepseek_score,
            "deepseek_tier": item.deepseek_tier,
            "deepseek_action": item.deepseek_action,
            "created_at": item.created_at,
        }
        for item in (await db.scalars(select(JobEvaluation).where(JobEvaluation.job_lead_id == job.id))).all()
    ]
    run_rows = (
        await db.execute(
            select(ScoutRun, ScoutRunJob)
            .join(ScoutRunJob, ScoutRunJob.run_id == ScoutRun.id)
            .where(ScoutRunJob.job_lead_id == job.id)
            .order_by(ScoutRun.started_at.desc())
        )
    ).all()
    runs = [
        {
            "id": run.id,
            "started_at": run.started_at,
            "position": run_job.position,
            "url_mode": run.url_mode,
            "company_mode": run.company_mode,
        }
        for run, run_job in run_rows
    ]
    return JobDetail(**card.model_dump(), description=job.description_text, tags=job.tags, evaluations=evaluations, runs=runs)


@router.patch("/jobs/{job_id}/status", response_model=JobCard)
async def update_status(job_id: uuid.UUID, payload: StatusUpdate, db: AsyncSession = Depends(get_db)) -> JobCard:
    row = (
        await db.execute(
            select(JobLead, JobUserState)
            .join(JobUserState, JobUserState.job_lead_id == JobLead.id)
            .where(JobLead.id == job_id)
        )
    ).first()
    if row is None:
        raise HTTPException(status_code=404, detail="Job not found")
    job, state = row
    if payload.action_status is not None:
        if payload.action_status not in ACTION_STATUSES:
            raise HTTPException(status_code=422, detail="Invalid action_status")
        previous = state.action_status
        state.action_status = payload.action_status
        if payload.action_status == "applied" and previous != "applied" and state.applied_at is None:
            state.applied_at = datetime.now(timezone.utc)
    if payload.result_status is not None:
        if payload.result_status not in RESULT_STATUSES:
            raise HTTPException(status_code=422, detail="Invalid result_status")
        state.result_status = payload.result_status
    if payload.notes is not None:
        state.notes = payload.notes
    state.status_updated_at = datetime.now(timezone.utc)
    await db.commit()
    await db.refresh(state)
    return await card_from_job(db, job, state)


@router.get("/runs", response_model=list[RunSummary])
async def list_runs(db: AsyncSession = Depends(get_db), limit: int = Query(50, ge=1, le=200)) -> list[RunSummary]:
    runs = (
        await db.scalars(select(ScoutRun).order_by(ScoutRun.started_at.desc()).limit(limit))
    ).all()
    return [
        RunSummary(
            id=run.id,
            started_at=run.started_at,
            finished_at=run.finished_at,
            status=run.status,
            jobs_requested=run.jobs_requested,
            provider_records=run.provider_records,
            raw_jobs_count=run.raw_jobs_count,
            filtered_jobs_count=run.filtered_jobs_count,
            url_mode=run.url_mode,
            company_mode=run.company_mode,
            freshness_days=run.freshness_days,
            include_seen=run.include_seen,
            company_names=run.company_names,
            company_domains=run.company_domains,
            discard_report=run.discard_report or {},
            error_message=run.error_message,
        )
        for run in runs
    ]


@router.get("/runs/{run_id}/jobs", response_model=JobListResponse)
async def list_run_jobs(
    run_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    limit: int = Query(100, ge=1, le=200),
    offset: int = Query(0, ge=0),
) -> JobListResponse:
    return await list_jobs(db, limit=limit, offset=offset, run_id=run_id, include_archived=True)
