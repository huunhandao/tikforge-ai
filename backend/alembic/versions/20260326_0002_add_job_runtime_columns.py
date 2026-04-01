"""merge runtime columns revision

Revision ID: 20260326_0002
Revises: 20260325_0002
Create Date: 2026-03-26 00:00:00.000000

"""

revision = "20260326_0002"
down_revision = "20260325_0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # No-op revision to preserve existing revision ID while linearizing history.
    pass


def downgrade() -> None:
    # No-op to match upgrade() behavior for this merge revision.
    pass
