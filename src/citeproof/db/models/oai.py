"""Chỉ mục OAI-PMH cục bộ của tạp chí OJS trong nước (chức năng #2, PR10b)."""

from datetime import datetime

from sqlalchemy import DateTime, Index, Text, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from citeproof.db.base import Base, IdCreatedMixin


class OaiRecord(IdCreatedMixin, Base):
    __tablename__ = "oai_records"
    __table_args__ = (
        UniqueConstraint("endpoint", "identifier"),
        Index(
            "ix_oai_records_title_norm_trgm",
            "title_norm",
            postgresql_using="gin",
            postgresql_ops={"title_norm": "gin_trgm_ops"},
        ),
        Index(
            "ix_oai_records_alt_title_norm_trgm",
            "alt_title_norm",
            postgresql_using="gin",
            postgresql_ops={"alt_title_norm": "gin_trgm_ops"},
        ),
    )

    endpoint: Mapped[str] = mapped_column(Text)
    identifier: Mapped[str] = mapped_column(Text)
    datestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    deleted: Mapped[bool] = mapped_column(default=False)
    title: Mapped[str | None] = mapped_column(Text)
    title_norm: Mapped[str | None] = mapped_column(Text)
    alt_title: Mapped[str | None] = mapped_column(Text)
    alt_title_norm: Mapped[str | None] = mapped_column(Text)
    authors: Mapped[list[str]] = mapped_column(JSONB, default=list)
    year: Mapped[int | None]
    venue: Mapped[str | None] = mapped_column(Text)
    doi: Mapped[str | None] = mapped_column(Text)
    article_url: Mapped[str | None] = mapped_column(Text)
    galley_urls: Mapped[list[str]] = mapped_column(JSONB, default=list)
    language: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class OaiHarvestState(Base):
    """Tiến độ thu thập của một endpoint: datestamp lớn nhất đã lưu và token đang dở."""

    __tablename__ = "oai_harvest_state"

    endpoint: Mapped[str] = mapped_column(Text, primary_key=True)
    # Mốc `from` của lần thu thập kế tiếp: chỉ tiến khi một danh sách chạy xong hết.
    last_datestamp: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resumption_token: Mapped[str | None] = mapped_column(Text)
    # `responseDate` của trang đầu danh sách đang dở; thành `last_datestamp` khi danh sách xong.
    list_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
