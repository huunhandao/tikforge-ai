"""create video_jobs table

Revision ID: 20260325_0001
Revises:
Create Date: 2026-03-25 00:00:00.000000

"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "20260325_0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    status_enum = postgresql.ENUM(
        "queued",
        "processing",
        "completed",
        "failed",
        name="jobstatus",
        create_type=False,
    )
    status_enum.create(op.get_bind(), checkfirst=True)

    op.create_table(
        "video_jobs",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("task_id", sa.String(length=50), nullable=False),
        sa.Column("niche", sa.String(length=100), nullable=False),
        sa.Column("product_link", sa.Text(), nullable=False),
        sa.Column("status", status_enum, nullable=False,
                  server_default="queued"),
        sa.Column("result_payload", postgresql.JSONB(
            astext_type=sa.Text()), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_video_jobs_niche"),
                    "video_jobs", ["niche"], unique=False)
    op.create_index(op.f("ix_video_jobs_status"),
                    "video_jobs", ["status"], unique=False)
    op.create_index(op.f("ix_video_jobs_task_id"),
                    "video_jobs", ["task_id"], unique=True)


def downgrade() -> None:
    op.drop_index(op.f("ix_video_jobs_task_id"), table_name="video_jobs")
    op.drop_index(op.f("ix_video_jobs_status"), table_name="video_jobs")
    op.drop_index(op.f("ix_video_jobs_niche"), table_name="video_jobs")
    op.drop_table("video_jobs")

    status_enum = postgresql.ENUM(
        "queued",
        "processing",
        "completed",
        "failed",
        name="jobstatus",
        create_type=False,
    )
    status_enum.drop(op.get_bind(), checkfirst=True)
