"""Nguồn `oai_index`: tra chỉ mục OAI-PMH cục bộ của tạp chí trong nước (chức năng #2, PR10b).

Không gọi mạng và không gửi dữ liệu người dùng ra ngoài (bản ghi đã được `cli harvest-oai`
thu thập). Tìm bằng toán tử trigram `%` của pg_trgm (dùng index GIN) trên tiêu đề chính và
tiêu đề thứ hai đã bỏ dấu, xếp theo độ tương đồng; lọc năm ±1 khi có. Bản ghi bị xóa bỏ qua.
"""

from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from citeproof.core.domain import ParsedReference
from citeproof.db.models import OaiRecord
from citeproof.integrations.metadata.base import search_fields, title_query, year_window
from citeproof.integrations.metadata.dspace import vn_author
from citeproof.integrations.metadata.models import WorkRecord
from citeproof.integrations.oai_pmh import oai_title_key

NAME = "oai_index"
_LANGUAGES = {"vie": "vi", "vi": "vi", "eng": "en", "en": "en"}


class OaiIndexConnector:
    name = NAME

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def get_by_doi(self, doi: str) -> WorkRecord | None:
        return None

    async def search(self, ref: ParsedReference, limit: int = 5) -> list[WorkRecord]:
        return await self._search(title_query(search_fields(ref)), year=ref.year, limit=limit)

    async def search_text(
        self, query: str, *, year: int | None = None, limit: int = 5
    ) -> list[WorkRecord]:
        return await self._search(query, year=year, limit=limit)

    async def _search(self, query: str, *, year: int | None, limit: int) -> list[WorkRecord]:
        key = oai_title_key(query)
        if not key:
            return []
        primary = func.similarity(func.coalesce(OaiRecord.title_norm, ""), key)
        alternate = func.similarity(func.coalesce(OaiRecord.alt_title_norm, ""), key)
        score = func.greatest(primary, alternate)
        stmt = (
            select(OaiRecord, primary.label("primary"), alternate.label("alternate"))
            .where(
                OaiRecord.deleted.is_(False),
                or_(OaiRecord.title_norm.op("%")(key), OaiRecord.alt_title_norm.op("%")(key)),
            )
            .order_by(score.desc(), OaiRecord.identifier)
            .limit(limit)
        )
        if year is not None:
            low, high = year_window(year)
            stmt = stmt.where(or_(OaiRecord.year.is_(None), OaiRecord.year.between(low, high)))
        async with self._session_factory() as session:
            rows = (await session.execute(stmt)).all()
        return [_record(row.OaiRecord, row.primary, row.alternate) for row in rows]


def _record(row: OaiRecord, primary: Any, alternate: Any) -> WorkRecord:
    use_alt = row.alt_title is not None and float(alternate or 0) > float(primary or 0)
    title = row.alt_title if use_alt and row.alt_title else (row.title or row.alt_title or "")
    return WorkRecord(
        source=NAME,
        source_id=row.identifier,
        title=title,
        authors=[a for a in (vn_author(n) for n in row.authors or []) if a],
        year=row.year,
        venue=row.venue,
        doi=row.doi,
        language=_LANGUAGES.get((row.language or "").lower()),
    )
