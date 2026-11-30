"""Truy xuất vector và hybrid trong một nguồn (chức năng #1, ADR-012)."""

import dataclasses
import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from citeproof.core.settings import Settings
from citeproof.db.models import RetrievalResult, SourceChunk
from citeproof.llm.cache import InMemoryCacheStore
from citeproof.llm.providers.scripted import ScriptedProvider
from citeproof.llm.types import CacheMode
from citeproof.modules.retrieval.embedding import CachedEmbedder
from citeproof.modules.retrieval.fusion import rrf
from citeproof.modules.retrieval.lexical import LexicalHit
from citeproof.modules.retrieval.pairs import load_pairs
from citeproof.modules.retrieval.retriever import Retriever
from citeproof.modules.retrieval.vector import VectorHit, vector_search
from citeproof.pipeline.config import RunConfig, load_run_info
from tests.modules.retrieval.helpers import (
    ConceptEmbedder,
    add_source,
    concept_vector,
    set_embeddings,
)
from tests.modules.retrieval.test_retrieve_stage import _rows, _setup, fenced_test_session
from tests.pipeline.helpers import make_test_deps

SessionFactory = async_sessionmaker[AsyncSession]
CHUNKS = [
    "We train on a public dataset of news articles.",
    "Residual connections between layers stabilise training.",
    "The appendix covers licensing terms for the code.",
    "Overall accuracy reaches 95.7% on the test split.",
]


def test_rrf_mixes_lexical_and_vector() -> None:
    a, b, c = (uuid.UUID(int=i + 1) for i in range(3))
    fused = rrf(
        {
            "original": [LexicalHit(a, 0, 0.4), LexicalHit(b, 1, 0.1)],
            "original:vec": [VectorHit(b, 1, 0.9), VectorHit(c, 2, 0.3)],
        },
        limit=10,
    )
    assert [chunk.chunk_index for chunk in fused] == [1, 0, 2]
    top = fused[0]
    assert (top.score_lexical, top.score_vector) == (0.1, 0.9)
    assert fused[1].score_vector is None and fused[2].score_lexical is None


@pytest.mark.db
async def test_vector_search_orders_by_similarity_within_source(
    session_factory: SessionFactory, clean_db: None
) -> None:
    source = await add_source(session_factory, CHUNKS)
    other = await add_source(session_factory, ["Residual connections everywhere."])
    await set_embeddings(session_factory, source)
    await set_embeddings(session_factory, other)
    async with session_factory() as s:
        hits = await vector_search(s, source, concept_vector("kết nối tắt"), 2, model="fake-embed")
        own = {
            c.id
            for c in (
                await s.execute(select(SourceChunk).where(SourceChunk.source_file_id == source))
            ).scalars()
        }
    assert hits[0].chunk_index == 1
    assert {h.chunk_id for h in hits} <= own
    assert hits[0].score > hits[1].score


@pytest.mark.db
async def test_vector_search_filters_model_and_null(
    session_factory: SessionFactory, clean_db: None
) -> None:
    source = await add_source(session_factory, CHUNKS)
    await set_embeddings(session_factory, source, skip=(1,))
    async with session_factory() as s:
        hits = await vector_search(s, source, concept_vector("residual"), 10, model="fake-embed")
        other_model = await vector_search(s, source, concept_vector("residual"), 10, model="khac")
    assert 1 not in {h.chunk_index for h in hits}
    assert len(hits) == 3
    assert other_model == []


@pytest.mark.db
async def test_vector_min_similarity_drops_far_chunks(
    session_factory: SessionFactory, clean_db: None
) -> None:
    source = await add_source(session_factory, CHUNKS)
    await set_embeddings(session_factory, source)
    async with session_factory() as s:
        hits = await vector_search(
            s, source, concept_vector("accuracy"), 10, model="fake-embed", min_similarity=0.5
        )
    assert [h.chunk_index for h in hits] == [3]


async def _hybrid_setup(
    session_factory: SessionFactory,
    settings: Settings,
    *,
    claim: tuple[str, str],
    retrieval: str = "hybrid",
    cross_lingual: str = "X1",
    embedder_model: str = "fake-embed",
    embedder_name: str = "openai_compatible:emb.test",
    frozen_provider: str | None = None,
) -> tuple[Retriever, uuid.UUID, uuid.UUID]:
    config = RunConfig().model_copy(
        update={
            "retrieval": retrieval,
            "embedding_model": "fake-embed",
            "embedding_provider": frozen_provider,
            "cross_lingual": cross_lingual,
        }
    )
    run_id, _, source_id, _ = await _setup(
        session_factory, [claim], chunks=CHUNKS, config=config.model_dump(mode="json")
    )
    await set_embeddings(session_factory, source_id)
    embedder = CachedEmbedder(
        ConceptEmbedder(embedder_model, embedder_name),
        InMemoryCacheStore(),
        mode=CacheMode.READ_WRITE,
        dimensions=None,
        chunk_namespace=None,
    )
    deps = dataclasses.replace(
        make_test_deps(settings, session_factory, provider=ScriptedProvider([])), embedder=embedder
    )
    return Retriever(deps), run_id, source_id


async def _retrieve(
    session_factory: SessionFactory, retriever: Retriever, run_id: uuid.UUID, source_id: uuid.UUID
):  # type: ignore[no-untyped-def]
    async with session_factory() as s:
        info = await load_run_info(s, run_id)
        [pair] = await load_pairs(s, info)
        output = await retriever.retrieve(
            s, info=info, pair=pair, source_file_id=source_id, ctx=retriever.call_context(info)
        )
    async with fenced_test_session(session_factory) as s:
        await retriever.write_results(
            s, info=info, pair=pair, source_file_id=source_id, output=output
        )
    return output


@pytest.mark.db
async def test_retriever_hybrid_writes_vec_rows(
    session_factory: SessionFactory, clean_db: None, settings: Settings
) -> None:
    retriever, run_id, source_id = await _hybrid_setup(
        session_factory, settings, claim=("Overall accuracy reaches 95.7%", "en")
    )
    output = await _retrieve(session_factory, retriever, run_id, source_id)
    assert set(output.by_variant) == {"original", "original:vec"}
    rows = await _rows(session_factory, run_id)
    vec = [r for r in rows if r.query_variant == "original:vec"]
    lexical = [r for r in rows if r.query_variant == "original"]
    assert vec and all(r.score_vector is not None and r.score_lexical is None for r in vec)
    assert lexical and all(r.score_vector is None for r in lexical)


@pytest.mark.db
async def test_retriever_x1_hybrid_finds_paraphrase(
    session_factory: SessionFactory, clean_db: None, settings: Settings
) -> None:
    retriever, run_id, source_id = await _hybrid_setup(
        session_factory, settings, claim=("Mạng dùng kết nối tắt giữa các tầng", "vi")
    )
    output = await _retrieve(session_factory, retriever, run_id, source_id)
    assert output.by_variant.get("original", []) == []
    assert output.fused and output.fused[0].chunk_index == 1


@pytest.mark.db
async def test_lexical_mode_unchanged_even_with_embedder(
    session_factory: SessionFactory, clean_db: None, settings: Settings
) -> None:
    retriever, run_id, source_id = await _hybrid_setup(
        session_factory,
        settings,
        claim=("Overall accuracy reaches 95.7%", "en"),
        retrieval="lexical",
    )
    output = await _retrieve(session_factory, retriever, run_id, source_id)
    assert set(output.by_variant) == {"original"}
    async with session_factory() as s:
        variants = set((await s.execute(select(RetrievalResult.query_variant))).scalars())
    assert variants == {"original"}


@pytest.mark.db
async def test_vector_branch_skipped_when_embedder_model_differs(
    session_factory: SessionFactory, clean_db: None, settings: Settings
) -> None:
    retriever, run_id, source_id = await _hybrid_setup(
        session_factory,
        settings,
        claim=("Overall accuracy reaches 95.7%", "en"),
        embedder_model="model-moi",
    )
    output = await _retrieve(session_factory, retriever, run_id, source_id)
    assert set(output.by_variant) == {"original"}


@pytest.mark.db
async def test_vector_branch_skipped_when_embedding_endpoint_changed(
    session_factory: SessionFactory, clean_db: None, settings: Settings
) -> None:
    retriever, run_id, source_id = await _hybrid_setup(
        session_factory,
        settings,
        claim=("Overall accuracy reaches 95.7%", "en"),
        embedder_name="openai_compatible:new.host",
        frozen_provider="openai_compatible:old.host",
    )
    output = await _retrieve(session_factory, retriever, run_id, source_id)
    assert set(output.by_variant) == {"original"}


@pytest.mark.db
async def test_vector_branch_runs_when_endpoint_matches_frozen_identity(
    session_factory: SessionFactory, clean_db: None, settings: Settings
) -> None:
    retriever, run_id, source_id = await _hybrid_setup(
        session_factory,
        settings,
        claim=("Overall accuracy reaches 95.7%", "en"),
        frozen_provider="openai_compatible:emb.test",
    )
    output = await _retrieve(session_factory, retriever, run_id, source_id)
    assert "original:vec" in output.by_variant
