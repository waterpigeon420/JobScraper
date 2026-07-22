"""add review ledger tables

Revision ID: 0003_review_ledger
Revises: 0002_drop_scrape_logs
Create Date: 2026-06-23 00:00:00.000000
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0003_review_ledger"
down_revision = "0002"
branch_labels = None
depends_on = None


def _json_type() -> sa.types.TypeEngine:
    return postgresql.JSONB(astext_type=sa.Text()).with_variant(sa.JSON(), "sqlite")


def upgrade() -> None:
    op.create_table(
        "scout_runs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(length=30), nullable=False),
        sa.Column("jobs_requested", sa.Integer(), nullable=False),
        sa.Column("provider_records", sa.Integer(), nullable=False),
        sa.Column("raw_jobs_count", sa.Integer(), nullable=False),
        sa.Column("filtered_jobs_count", sa.Integer(), nullable=False),
        sa.Column("url_mode", sa.String(length=30), nullable=False),
        sa.Column("company_mode", sa.String(length=30), nullable=False),
        sa.Column("freshness_days", sa.Integer(), nullable=True),
        sa.Column("include_seen", sa.Boolean(), nullable=False),
        sa.Column("company_names", _json_type(), nullable=False),
        sa.Column("company_domains", _json_type(), nullable=False),
        sa.Column("query_plan", _json_type(), nullable=False),
        sa.Column("output_paths", _json_type(), nullable=False),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_scout_runs_status", "scout_runs", ["status"])

    op.create_table(
        "job_leads",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("source_key", sa.String(length=2048), nullable=False),
        sa.Column("provider_job_id", sa.String(length=100), nullable=True),
        sa.Column("title", sa.String(length=500), nullable=False),
        sa.Column("company", sa.String(length=255), nullable=False),
        sa.Column("location", sa.String(length=255), nullable=True),
        sa.Column("description_text", sa.Text(), nullable=False),
        sa.Column("source_name", sa.String(length=100), nullable=False),
        sa.Column("selected_url", sa.String(length=2048), nullable=False),
        sa.Column("selected_url_type", sa.String(length=30), nullable=False),
        sa.Column("final_url", sa.String(length=2048), nullable=True),
        sa.Column("source_url", sa.String(length=2048), nullable=True),
        sa.Column("provider_url", sa.String(length=2048), nullable=True),
        sa.Column("salary_min", sa.Integer(), nullable=True),
        sa.Column("salary_max", sa.Integer(), nullable=True),
        sa.Column("salary_currency", sa.String(length=10), nullable=True),
        sa.Column("salary_level_hint", sa.String(length=255), nullable=True),
        sa.Column("posted_date", sa.DateTime(timezone=True), nullable=True),
        sa.Column("tags", _json_type(), nullable=False),
        sa.Column("first_seen", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("last_seen", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("source_key"),
    )
    op.create_index("ix_job_leads_company", "job_leads", ["company"])
    op.create_index("ix_job_leads_location", "job_leads", ["location"])
    op.create_index("ix_job_leads_posted_date", "job_leads", ["posted_date"])
    op.create_index("ix_job_leads_provider_job_id", "job_leads", ["provider_job_id"])
    op.create_index("ix_job_leads_selected_url_type", "job_leads", ["selected_url_type"])
    op.create_index("ix_job_leads_source_key", "job_leads", ["source_key"])
    op.create_index("ix_job_leads_is_active", "job_leads", ["is_active"])

    op.create_table(
        "scout_run_jobs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("job_lead_id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["job_lead_id"], ["job_leads.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["run_id"], ["scout_runs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("run_id", "job_lead_id", name="uq_scout_run_job"),
    )
    op.create_index("ix_scout_run_jobs_job_lead_id", "scout_run_jobs", ["job_lead_id"])
    op.create_index("ix_scout_run_jobs_run_id", "scout_run_jobs", ["run_id"])

    op.create_table(
        "job_user_states",
        sa.Column("job_lead_id", sa.Uuid(), nullable=False),
        sa.Column("action_status", sa.String(length=40), nullable=False),
        sa.Column("result_status", sa.String(length=40), nullable=False),
        sa.Column("notes", sa.Text(), nullable=False),
        sa.Column("applied_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status_updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["job_lead_id"], ["job_leads.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("job_lead_id"),
    )
    op.create_index("ix_job_user_states_action_status", "job_user_states", ["action_status"])
    op.create_index("ix_job_user_states_result_status", "job_user_states", ["result_status"])

    op.create_table(
        "job_evaluations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("job_lead_id", sa.Uuid(), nullable=False),
        sa.Column("embedding_score", sa.Float(), nullable=True),
        sa.Column("embedding_similarity", sa.Float(), nullable=True),
        sa.Column("deepseek_score", sa.Integer(), nullable=True),
        sa.Column("deepseek_tier", sa.String(length=60), nullable=True),
        sa.Column("deepseek_action", sa.String(length=60), nullable=True),
        sa.Column("deepseek_confidence", sa.String(length=30), nullable=True),
        sa.Column("suggested_resume", sa.String(length=255), nullable=True),
        sa.Column("why", _json_type(), nullable=False),
        sa.Column("watchouts", _json_type(), nullable=False),
        sa.Column("missing_evidence", _json_type(), nullable=False),
        sa.Column("dealbreaker", sa.Boolean(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["job_lead_id"], ["job_leads.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["run_id"], ["scout_runs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("run_id", "job_lead_id", name="uq_job_eval_run_job"),
    )
    op.create_index("ix_job_evaluations_deepseek_action", "job_evaluations", ["deepseek_action"])
    op.create_index("ix_job_evaluations_deepseek_score", "job_evaluations", ["deepseek_score"])
    op.create_index("ix_job_evaluations_embedding_score", "job_evaluations", ["embedding_score"])
    op.create_index("ix_job_evaluations_job_lead_id", "job_evaluations", ["job_lead_id"])
    op.create_index("ix_job_evaluations_run_id", "job_evaluations", ["run_id"])


def downgrade() -> None:
    op.drop_index("ix_job_evaluations_run_id", table_name="job_evaluations")
    op.drop_index("ix_job_evaluations_job_lead_id", table_name="job_evaluations")
    op.drop_index("ix_job_evaluations_embedding_score", table_name="job_evaluations")
    op.drop_index("ix_job_evaluations_deepseek_score", table_name="job_evaluations")
    op.drop_index("ix_job_evaluations_deepseek_action", table_name="job_evaluations")
    op.drop_table("job_evaluations")
    op.drop_index("ix_job_user_states_result_status", table_name="job_user_states")
    op.drop_index("ix_job_user_states_action_status", table_name="job_user_states")
    op.drop_table("job_user_states")
    op.drop_index("ix_scout_run_jobs_run_id", table_name="scout_run_jobs")
    op.drop_index("ix_scout_run_jobs_job_lead_id", table_name="scout_run_jobs")
    op.drop_table("scout_run_jobs")
    op.drop_index("ix_job_leads_is_active", table_name="job_leads")
    op.drop_index("ix_job_leads_source_key", table_name="job_leads")
    op.drop_index("ix_job_leads_selected_url_type", table_name="job_leads")
    op.drop_index("ix_job_leads_provider_job_id", table_name="job_leads")
    op.drop_index("ix_job_leads_posted_date", table_name="job_leads")
    op.drop_index("ix_job_leads_location", table_name="job_leads")
    op.drop_index("ix_job_leads_company", table_name="job_leads")
    op.drop_table("job_leads")
    op.drop_index("ix_scout_runs_status", table_name="scout_runs")
    op.drop_table("scout_runs")
