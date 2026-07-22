"""add min years required to job leads

Revision ID: 0005_job_lead_min_years_required
Revises: 0004_scout_run_discard_report
Create Date: 2026-07-15 00:00:00.000000
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0005_job_lead_min_years_required"
down_revision = "0004_scout_run_discard_report"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("job_leads", sa.Column("min_years_required", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("job_leads", "min_years_required")
