"""Truy xuất vector trong một nguồn: cosine trên `source_chunks.embedding` (ADR-012).

Chỉ xét chunk của đúng `source_file_id`, có vector và `embedding_model` khớp model đóng băng
của lần chạy (chunk nhúng bằng model khác không so sánh được). Tìm chính xác (không index ANN):
một nguồn chỉ vài trăm chunk, và kết quả phải lặp lại được khi phát lại.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from citeproof.db.models import SourceChunk

__all__ = ["VectorHit", "vector_search"]


@dataclass(frozen=True)
class VectorHit:
    chunk_id: UUID
    chunk_index: int
    # Độ tương đồng cosine (1 - khoảng cách).
    score: float


async def vector_search(
    session: AsyncSession,
    source_file_id: UUID,
    query: Sequence[float],
    k: int,
    *,
    model: str,
    min_similarity: float = 0.0,
    section: str | None = None,
) -> list[VectorHit]:
    """Top-`k` chunk gần `query` nhất, theo độ tương đồng giảm dần rồi `chunk_index`."""
    distance = SourceChunk.embedding.cosine_distance(list(query))
    stmt = (
        select(SourceChunk.id, SourceChunk.chunk_index, distance.label("distance"))
        .where(
            SourceChunk.source_file_id == source_file_id,
            SourceChunk.embedding.is_not(None),
            SourceChunk.embedding_model == model,
        )
        .order_by(distance, SourceChunk.chunk_index)
        .limit(k)
    )
    if section is not None:
        stmt = stmt.where(SourceChunk.section == section)
    if min_similarity > 0:
        stmt = stmt.where(distance <= 1.0 - min_similarity)
    rows = (await session.execute(stmt)).all()
    return [VectorHit(row.id, row.chunk_index, 1.0 - float(row.distance)) for row in rows]
