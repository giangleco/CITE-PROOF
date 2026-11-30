"""Cache embedding theo namespace để phát lại tất định (chức năng #1, ADR-012)."""

from collections.abc import Sequence

import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from citeproof.db.models import Document, LLMCacheEntry
from citeproof.db.models.sources import EMBEDDING_DIM
from citeproof.llm.cache import InMemoryCacheStore, PgCacheStore, doc_namespace
from citeproof.llm.types import CacheMissError, CacheMode, CallContext
from citeproof.modules.retrieval.embedding import CachedEmbedder, NoEmbedder
from tests.db.factories import make_document

SessionFactory = async_sessionmaker[AsyncSession]
EVAL_NS = "eval:mini@abc123"


class _Inner:
    model = "bge-m3"

    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        self.calls.append(list(texts))
        return [[float(len(t))] + [0.0] * (EMBEDDING_DIM - 1) for t in texts]


def _ctx(namespace: str = EVAL_NS) -> CallContext:
    return CallContext(namespace=namespace, document_id=None, run_id=None, stage="S7")


def _cached(
    inner: _Inner, *, mode: CacheMode = CacheMode.READ_WRITE, chunk_namespace: str | None = None
) -> CachedEmbedder:
    return CachedEmbedder(
        inner, InMemoryCacheStore(), mode=mode, dimensions=None, chunk_namespace=chunk_namespace
    )


async def test_query_embedding_cached_per_namespace() -> None:
    inner = _Inner()
    embedder = _cached(inner)
    first = await embedder.embed_query("Mô hình đạt 95,7%", _ctx())
    again = await embedder.embed_query("Mô hình đạt 95,7%", _ctx())
    assert first == again and len(first) == EMBEDDING_DIM
    assert inner.calls == [["Mô hình đạt 95,7%"]]
    await embedder.embed_query("Mô hình đạt 95,7%", _ctx("eval:other@def456"))
    assert len(inner.calls) == 2
    assert embedder.model == "bge-m3"


async def test_replay_only_miss_raises() -> None:
    embedder = _cached(_Inner(), mode=CacheMode.REPLAY_ONLY)
    with pytest.raises(CacheMissError):
        await embedder.embed_query("chưa có", _ctx())


async def test_chunks_cached_only_with_chunk_namespace() -> None:
    inner = _Inner()
    product = _cached(inner)
    await product.embed(["a", "bb"])
    await product.embed(["a", "bb"])
    assert inner.calls == [["a", "bb"], ["a", "bb"]]

    inner = _Inner()
    evaluation = _cached(inner, chunk_namespace=EVAL_NS)
    first = await evaluation.embed(["a", "bb"])
    second = await evaluation.embed(["bb", "ccc"])
    assert inner.calls == [["a", "bb"], ["ccc"]]
    assert [v[0] for v in first] == [1.0, 2.0] and [v[0] for v in second] == [2.0, 3.0]


async def test_replay_only_chunks_need_cache() -> None:
    embedder = _cached(_Inner(), mode=CacheMode.REPLAY_ONLY, chunk_namespace=EVAL_NS)
    with pytest.raises(CacheMissError):
        await embedder.embed(["chưa có"])


async def test_no_embedder_has_no_query_vectors() -> None:
    assert await NoEmbedder().embed_query("x", _ctx()) is None


@pytest.mark.db
async def test_query_cache_deleted_with_document(
    session_factory: SessionFactory, clean_db: None
) -> None:
    async with session_factory() as s:
        doc = await make_document(s)
        await s.commit()
        doc_id = doc.id
    embedder = CachedEmbedder(
        _Inner(),
        PgCacheStore(session_factory),
        mode=CacheMode.READ_WRITE,
        dimensions=None,
        chunk_namespace=None,
    )
    ctx = CallContext(namespace=doc_namespace(doc_id), document_id=doc_id, run_id=None, stage="S7")
    await embedder.embed_query("nhận định", ctx)
    async with session_factory() as s:
        assert (await s.execute(select(LLMCacheEntry))).scalar_one().task == "embedding"
        await s.execute(delete(Document).where(Document.id == doc_id))
        await s.commit()
        assert (await s.execute(select(LLMCacheEntry))).first() is None


async def test_fresh_mode_calls_network_and_bypasses_cache() -> None:
    inner = _Inner()
    store = InMemoryCacheStore()
    stale = CachedEmbedder(
        inner, store, mode=CacheMode.READ_WRITE, dimensions=None, chunk_namespace=None
    )
    await stale.embed_query("abc", _ctx())

    class _Newer(_Inner):
        async def embed(self, texts: Sequence[str]) -> list[list[float]]:
            self.calls.append(list(texts))
            return [[9.0] + [0.0] * (EMBEDDING_DIM - 1) for _ in texts]

    newer = _Newer()
    fresh = CachedEmbedder(
        newer, store, mode=CacheMode.FRESH, dimensions=None, chunk_namespace=None
    )
    vector = await fresh.embed_query("abc", _ctx())
    assert vector[0] == 9.0
    assert newer.calls == [["abc"]]
    again = await stale.embed_query("abc", _ctx())
    assert again[0] == 3.0  # FRESH không ghi đè cache (như LLMClient)


def test_cached_embedder_exposes_endpoint_identity() -> None:
    class _Named(_Inner):
        name = "openai_compatible:emb.example"

    embedder = CachedEmbedder(
        _Named(),
        InMemoryCacheStore(),
        mode=CacheMode.READ_WRITE,
        dimensions=None,
        chunk_namespace=None,
    )
    assert embedder.identity == "openai_compatible:emb.example"
    assert NoEmbedder().identity is None
