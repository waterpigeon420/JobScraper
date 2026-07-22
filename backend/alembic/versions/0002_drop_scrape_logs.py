"""drop obsolete scraper run log

Revision ID: 0002
Revises: 0001
Create Date: 2026-06-10 00:00:00.000000
"""

from alembic import op
import sqlalchemy as sa


revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_table("scrape_logs")


def downgrade() -> None:
    op.create_table(
        "scrape_logs",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column("scraper_name", sa.String(100), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("jobs_found", sa.Integer(), default=0),
        sa.Column("jobs_new", sa.Integer(), default=0),
        sa.Column("jobs_updated", sa.Integer(), default=0),
        sa.Column("jobs_failed", sa.Integer(), default=0),
        sa.Column("success", sa.Boolean(), default=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
