"""oai_records, oai_harvest_state: chỉ mục OAI-PMH cục bộ của tạp chí trong nước (chức năng #2)

Revision ID: 0014
Revises: 0013
Create Date: 2026-11-30 21:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "oai_records",
        sa.Column("endpoint", sa.Text(), nullable=False),
        sa.Column("identifier", sa.Text(), nullable=False),
        sa.Column("datestamp", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deleted", sa.Boolean(), nullable=False),
        sa.Column("title", sa.Text(), nullable=True),
        sa.Column("title_norm", sa.Text(), nullable=True),
        sa.Column("alt_title", sa.Text(), nullable=True),
        sa.Column("alt_title_norm", sa.Text(), nullable=True),
        sa.Column("authors", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("year", sa.Integer(), nullable=True),
        sa.Column("venue", sa.Text(), nullable=True),
        sa.Column("doi", sa.Text(), nullable=True),
        sa.Column("article_url", sa.Text(), nullable=True),
        sa.Column("galley_urls", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("language", sa.Text(), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_oai_records")),
        sa.UniqueConstraint("endpoint", "identifier", name=op.f("uq_oai_records_endpoint")),
    )
    op.create_index(
        "ix_oai_records_title_norm_trgm",
        "oai_records",
        ["title_norm"],
        unique=False,
        postgresql_using="gin",
        postgresql_ops={"title_norm": "gin_trgm_ops"},
    )
    op.create_index(
        "ix_oai_records_alt_title_norm_trgm",
        "oai_records",
        ["alt_title_norm"],
        unique=False,
        postgresql_using="gin",
        postgresql_ops={"alt_title_norm": "gin_trgm_ops"},
    )
    op.create_table(
        "oai_harvest_state",
        sa.Column("endpoint", sa.Text(), nullable=False),
        sa.Column("last_datestamp", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resumption_token", sa.Text(), nullable=True),
        sa.Column("list_started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("endpoint", name=op.f("pk_oai_harvest_state")),
    )


def downgrade() -> None:
    op.drop_table("oai_harvest_state")
    op.drop_index("ix_oai_records_alt_title_norm_trgm", table_name="oai_records")
    op.drop_index("ix_oai_records_title_norm_trgm", table_name="oai_records")
    op.drop_table("oai_records")
