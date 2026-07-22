"""add discard report to scout runs

Revision ID: 0004_scout_run_discard_report
Revises: 0003_review_ledger
Create Date: 2026-07-15 00:00:00.000000
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0004_scout_run_discard_report"
down_revision = "0003_review_ledger"
branch_labels = None
depends_on = None


def _json_type() -> sa.types.TypeEngine:
    return postgresql.JSONB(astext_type=sa.Text()).with_variant(sa.JSON(), "sqlite")


def upgrade() -> None:
    op.add_column(
        "scout_runs",
        sa.Column("discard_report", _json_type(), nullable=False, server_default=sa.text("'{}'")),
    )


def downgrade() -> None:
    op.drop_column("scout_runs", "discard_report")
