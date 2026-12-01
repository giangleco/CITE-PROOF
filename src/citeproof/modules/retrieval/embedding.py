"""Embedding cho chunk nguồn (S6) và truy vấn (S7, công cụ của A2) — ADR-007, ADR-012.

`Embedder` là giao thức S6/S7 dùng: `embed(texts)` cho chunk, `embed_query(text, ctx)` cho
truy vấn. `NoEmbedder` (mặc định khi chưa cấu hình) trả None nên `source_chunks.embedding` để
NULL và truy xuất chỉ lexical. `CachedEmbedder` bọc client thật (`integrations.embeddings`):

- Truy vấn được cache trong `llm_cache` theo namespace của lời gọi (`doc:<id>` bị xóa cùng tài
  liệu; `eval:…` cho bộ đánh giá), nên phát lại (`REPLAY_ONLY`) không gọi mạng và trả đúng vector
  cũ; thiếu cache → `CacheMissError` như lời gọi LLM.
- Chunk của sản phẩm không cache (vector đã nằm trong `source_chunks`); bộ đánh giá đặt
  `chunk_namespace` để S6 cũng phát lại được khi dựng lại DB đánh giá.
"""

import hashlib
import unicodedata
from collections.abc import Sequence
from typing import TYPE_CHECKING, Protocol
from uuid import UUID

from citeproof.llm.cache import CacheEntryMeta, CacheStore, canonical_json
from citeproof.llm.types import CacheMissError, CacheMode, CallContext

if TYPE_CHECKING:
    from citeproof.pipeline.config import RunConfig

TASK = "embedding"
_SCHEMA_VERSION = "1"


class TextEmbedder(Protocol):
    """Client embedding thật (gọi mạng)."""

    model: str

    async def embed(self, texts: Sequence[str]) -> list[list[float]]: ...


class Embedder(Protocol):
    # Tên model ghi vào `source_chunks.embedding_model`; None khi không tạo embedding.
    model: str | None
    # Định danh endpoint (`openai_compatible:<host>`); None khi không rõ hoặc không có.
    identity: str | None

    async def embed(self, texts: Sequence[str]) -> list[list[float]] | None: ...

    async def embed_query(self, text: str, ctx: CallContext) -> list[float] | None: ...


class NoEmbedder:
    """Không tạo embedding (khi chưa cấu hình `CITEPROOF_EMBEDDING_BASE_URL`)."""

    model: str | None = None
    identity: str | None = None

    async def embed(self, texts: Sequence[str]) -> list[list[float]] | None:
        return None

    async def embed_query(self, text: str, ctx: CallContext) -> list[float] | None:
        return None


class CachedEmbedder:
    def __init__(
        self,
        inner: TextEmbedder,
        store: CacheStore,
        *,
        mode: CacheMode,
        dimensions: int | None,
        chunk_namespace: str | None,
    ) -> None:
        self._inner = inner
        self._store = store
        self._mode = mode
        self._dimensions = dimensions
        self._chunk_namespace = chunk_namespace
        self.model: str | None = inner.model
        self.identity: str | None = getattr(inner, "name", None)

    def _key(self, namespace: str, text: str) -> str:
        payload = {
            "kind": TASK,
            "namespace": namespace,
            "model": self._inner.model,
            "dimensions": self._dimensions,
            "text": unicodedata.normalize("NFC", text),
        }
        return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()

    def _meta(self, namespace: str, document_id: UUID | None) -> CacheEntryMeta:
        return CacheEntryMeta(
            namespace=namespace,
            document_id=document_id,
            task=TASK,
            model=self._inner.model,
            prompt_version="-",
            schema_version=_SCHEMA_VERSION,
        )

    async def _cached_many(
        self, texts: Sequence[str], namespace: str, document_id: UUID | None
    ) -> list[list[float]]:
        keys = [self._key(namespace, text) for text in texts]
        if self._mode == CacheMode.FRESH:  # như LLMClient: gọi mạng, không đọc/ghi cache
            return await self._inner.embed(texts)
        found: dict[str, list[float]] = {}
        for key in dict.fromkeys(keys):
            entry = await self._store.get(key)
            if entry is not None:
                found[key] = [float(v) for v in entry["vector"]]
        unique = dict(zip(keys, texts, strict=True))
        missing = [(key, text) for key, text in unique.items() if key not in found]
        if missing and self._mode == CacheMode.REPLAY_ONLY:
            raise CacheMissError(missing[0][0])
        if missing:
            vectors = await self._inner.embed([text for _, text in missing])
            meta = self._meta(namespace, document_id)
            for (key, _), vector in zip(missing, vectors, strict=True):
                stored = await self._store.put(key, meta, {"vector": vector})
                found[key] = [float(v) for v in stored["vector"]]
        return [found[key] for key in keys]

    async def embed(self, texts: Sequence[str]) -> list[list[float]] | None:
        if not texts:
            return []
        if self._chunk_namespace is None:
            return await self._inner.embed(texts)
        return await self._cached_many(texts, self._chunk_namespace, None)

    async def embed_query(self, text: str, ctx: CallContext) -> list[float] | None:
        [vector] = await self._cached_many([text], ctx.namespace, ctx.document_id)
        return vector


def embedding_matches(config: "RunConfig", embedder: Embedder) -> bool:
    """Embedder hiện tại dùng được cho lần chạy: đúng model và (khi đã ghi) đúng endpoint."""
    if config.retrieval == "lexical" or config.embedding_model is None:
        return False
    if embedder.model != config.embedding_model:
        return False
    return config.embedding_provider is None or embedder.identity == config.embedding_provider
