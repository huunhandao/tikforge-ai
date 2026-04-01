"""add telemetry fields to video_jobs

Revision ID: 20260325_0002
Revises: 20260325_0001
Create Date: 2026-03-25 00:30:00.000000

"""

from alembic import op
import sqlalchemy as sa


revision = "20260325_0002"
down_revision = "20260325_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("video_jobs", sa.Column(
        "current_step", sa.String(length=50), nullable=True))
    op.add_column("video_jobs", sa.Column(
        "started_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("video_jobs", sa.Column(
        "finished_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("video_jobs", sa.Column(
        "duration_ms", sa.Integer(), nullable=True))
    op.add_column("video_jobs", sa.Column(
        "provider_cost_estimate", sa.Float(), nullable=True))


def downgrade() -> None:
    op.drop_column("video_jobs", "provider_cost_estimate")
    op.drop_column("video_jobs", "duration_ms")
    op.drop_column("video_jobs", "finished_at")
    op.drop_column("video_jobs", "started_at")
    op.drop_column("video_jobs", "current_step")
