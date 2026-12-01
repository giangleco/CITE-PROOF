"""Gộp kết quả của các biến thể truy vấn bằng Reciprocal Rank Fusion (spec §7.7, QĐ-24).

Biến thể có thể là lexical (`LexicalHit`) hoặc vector (`VectorHit`, ADR-012); điểm RRF chỉ dựa
trên hạng, còn `score_lexical` / `score_vector` giữ điểm gốc cao nhất của từng loại.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from uuid import UUID

from citeproof.modules.retrieval.lexical import LexicalHit
from citeproof.modules.retrieval.vector import VectorHit

Hit = LexicalHit | VectorHit

__all__ = ["ScoredChunk", "rrf"]


@dataclass(frozen=True)
class ScoredChunk:
    chunk_id: UUID
    chunk_index: int
    # Điểm cao nhất của chunk qua các biến thể, theo loại (None: loại đó không trả chunk này).
    score_lexical: float | None
    score_vector: float | None
    score_fused: float
    rank: int


def rrf(variants: Mapping[str, Sequence[Hit]], *, limit: int, k: int = 60) -> list[ScoredChunk]:
    """Điểm = Σ 1/(k + hạng) trên mỗi biến thể (hạng từ 1); đồng điểm theo `chunk_index`."""
    fused: dict[UUID, float] = {}
    index: dict[UUID, int] = {}
    lexical: dict[UUID, float] = {}
    vector: dict[UUID, float] = {}
    for name in sorted(variants):  # thứ tự cố định: tổng số thực không phụ thuộc thứ tự dict
        for rank, hit in enumerate(variants[name], start=1):
            fused[hit.chunk_id] = fused.get(hit.chunk_id, 0.0) + 1.0 / (k + rank)
            index[hit.chunk_id] = hit.chunk_index
            best = vector if isinstance(hit, VectorHit) else lexical
            if hit.chunk_id not in best or hit.score > best[hit.chunk_id]:
                best[hit.chunk_id] = hit.score
    ordered = sorted(fused, key=lambda cid: (-fused[cid], index[cid]))
    return [
        ScoredChunk(
            chunk_id=cid,
            chunk_index=index[cid],
            score_lexical=lexical.get(cid),
            score_vector=vector.get(cid),
            score_fused=fused[cid],
            rank=position,
        )
        for position, cid in enumerate(ordered[: max(limit, 0)], start=1)
    ]
