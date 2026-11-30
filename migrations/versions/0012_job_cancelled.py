"""jobs.status: thêm CANCELLED cho lần chạy bị hủy (chức năng #4)

Revision ID: 0012
Revises: 0011
Create Date: 2026-11-30 12:00:00.000000
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_NAME = "ck_jobs_status_enum"


def upgrade() -> None:
    op.drop_constraint(op.f(_NAME), "jobs", type_="check")
    op.create_check_constraint(
        op.f(_NAME), "jobs", "status IN ('QUEUED', 'RUNNING', 'DONE', 'FAILED', 'CANCELLED')"
    )


def downgrade() -> None:
    op.execute("UPDATE jobs SET status = 'FAILED' WHERE status = 'CANCELLED'")
    op.drop_constraint(op.f(_NAME), "jobs", type_="check")
    op.create_check_constraint(
        op.f(_NAME), "jobs", "status IN ('QUEUED', 'RUNNING', 'DONE', 'FAILED')"
    )
