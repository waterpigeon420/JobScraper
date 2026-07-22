from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, JSON, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


class ScoutRun(Base):
    __tablename__ = "scout_runs"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[str] = mapped_column(String(30), default="success", index=True)
    jobs_requested: Mapped[int] = mapped_column(Integer, default=0)
    provider_records: Mapped[int] = mapped_column(Integer, default=0)
    raw_jobs_count: Mapped[int] = mapped_column(Integer, default=0)
    filtered_jobs_count: Mapped[int] = mapped_column(Integer, default=0)
    url_mode: Mapped[str] = mapped_column(String(30), default="union")
    company_mode: Mapped[str] = mapped_column(String(30), default="boost")
    freshness_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    include_seen: Mapped[bool] = mapped_column(Boolean, default=False)
    company_names: Mapped[list] = mapped_column(JSON, default=list)
    company_domains: Mapped[list] = mapped_column(JSON, default=list)
    query_plan: Mapped[dict] = mapped_column(JSON, default=dict)
    output_paths: Mapped[dict] = mapped_column(JSON, default=dict)
    discard_report: Mapped[dict] = mapped_column(JSON, default=dict)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    jobs: Mapped[list["ScoutRunJob"]] = relationship(back_populates="run", cascade="all, delete-orphan")
    evaluations: Mapped[list["JobEvaluation"]] = relationship(back_populates="run", cascade="all, delete-orphan")


class JobLead(Base):
    __tablename__ = "job_leads"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    source_key: Mapped[str] = mapped_column(String(2048), nullable=False, unique=True, index=True)
    provider_job_id: Mapped[str | None] = mapped_column(String(100), nullable=True, index=True)
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    company: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    location: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    description_text: Mapped[str] = mapped_column(Text, nullable=False)
    source_name: Mapped[str] = mapped_column(String(100), nullable=False)
    selected_url: Mapped[str] = mapped_column(String(2048), nullable=False)
    selected_url_type: Mapped[str] = mapped_column(String(30), default="unknown", index=True)
    final_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    source_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    provider_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    salary_min: Mapped[int | None] = mapped_column(Integer, nullable=True)
    salary_max: Mapped[int | None] = mapped_column(Integer, nullable=True)
    salary_currency: Mapped[str | None] = mapped_column(String(10), nullable=True)
    salary_level_hint: Mapped[str | None] = mapped_column(String(255), nullable=True)
    min_years_required: Mapped[int | None] = mapped_column(Integer, nullable=True)
    posted_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    tags: Mapped[list] = mapped_column(JSON, default=list)
    first_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    state: Mapped["JobUserState"] = relationship(back_populates="job", cascade="all, delete-orphan", uselist=False)
    evaluations: Mapped[list["JobEvaluation"]] = relationship(back_populates="job", cascade="all, delete-orphan")
    runs: Mapped[list["ScoutRunJob"]] = relationship(back_populates="job", cascade="all, delete-orphan")


class ScoutRunJob(Base):
    __tablename__ = "scout_run_jobs"
    __table_args__ = (UniqueConstraint("run_id", "job_lead_id", name="uq_scout_run_job"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("scout_runs.id", ondelete="CASCADE"), index=True)
    job_lead_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("job_leads.id", ondelete="CASCADE"), index=True)
    position: Mapped[int] = mapped_column(Integer, default=0)

    run: Mapped[ScoutRun] = relationship(back_populates="jobs")
    job: Mapped[JobLead] = relationship(back_populates="runs")


class JobEvaluation(Base):
    __tablename__ = "job_evaluations"
    __table_args__ = (UniqueConstraint("run_id", "job_lead_id", name="uq_job_eval_run_job"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("scout_runs.id", ondelete="CASCADE"), index=True)
    job_lead_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("job_leads.id", ondelete="CASCADE"), index=True)
    embedding_score: Mapped[float | None] = mapped_column(Float, nullable=True, index=True)
    embedding_similarity: Mapped[float | None] = mapped_column(Float, nullable=True)
    deepseek_score: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    deepseek_tier: Mapped[str | None] = mapped_column(String(60), nullable=True)
    deepseek_action: Mapped[str | None] = mapped_column(String(60), nullable=True, index=True)
    deepseek_confidence: Mapped[str | None] = mapped_column(String(30), nullable=True)
    suggested_resume: Mapped[str | None] = mapped_column(String(255), nullable=True)
    why: Mapped[list] = mapped_column(JSON, default=list)
    watchouts: Mapped[list] = mapped_column(JSON, default=list)
    missing_evidence: Mapped[list] = mapped_column(JSON, default=list)
    dealbreaker: Mapped[bool] = mapped_column(Boolean, default=False)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    run: Mapped[ScoutRun] = relationship(back_populates="evaluations")
    job: Mapped[JobLead] = relationship(back_populates="evaluations")


class JobUserState(Base):
    __tablename__ = "job_user_states"

    job_lead_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("job_leads.id", ondelete="CASCADE"), primary_key=True)
    action_status: Mapped[str] = mapped_column(String(40), default="not_applied", index=True)
    result_status: Mapped[str] = mapped_column(String(40), default="none", index=True)
    notes: Mapped[str] = mapped_column(Text, default="")
    applied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status_updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    job: Mapped[JobLead] = relationship(back_populates="state")
