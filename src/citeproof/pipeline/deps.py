"""Phụ thuộc dùng chung của các stage và vòng đời của chúng (spec §6.3).

`open_deps` dựng một lần cho mỗi tiến trình worker và đóng mọi client khi thoát. Task
sau thêm trường (GROBID, metadata, embedder, agent) có giá trị mặc định vào cuối
`PipelineDeps`. `LLMClient` và `AgentRunner` dùng chung một provider (một client HTTP của SDK).
"""

from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path

import httpx
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import citeproof
from citeproof.core.enums import StageName
from citeproof.core.settings import Settings
from citeproof.integrations.embeddings import make_embedder
from citeproof.integrations.grobid import GrobidClient
from citeproof.integrations.http_safe import Resolver, SafeHttpClient
from citeproof.integrations.metadata import MetadataGateway, make_gateway_factory
from citeproof.integrations.oa import HostRateLimits
from citeproof.llm.agent_runner import AgentRunner
from citeproof.llm.cache import PgCacheStore, doc_namespace
from citeproof.llm.client import LLMClient
from citeproof.llm.factory import make_agent_runner, make_llm_client, make_provider
from citeproof.llm.prompts import PromptLoader
from citeproof.llm.providers.base import LLMProvider
from citeproof.llm.types import CacheMode, CallContext
from citeproof.modules.retrieval.embedding import CachedEmbedder, Embedder, NoEmbedder
from citeproof.pipeline.config import RunInfo
from citeproof.storage import Storage, make_storage

PROMPTS_ROOT = Path(citeproof.__file__).parent / "prompts"
# Timeout mặc định của client dùng chung; client gọi API đặt timeout riêng khi cần.
_HTTP_TIMEOUT_S = 30.0
# Thời gian tổng tối đa để tải một bản mở (mọi lần chuyển hướng và toàn bộ thân).
SOURCE_TOTAL_TIMEOUT_S = 60.0


@dataclass
class PipelineDeps:
    session_factory: async_sessionmaker[AsyncSession]
    storage: Storage
    settings: Settings
    # None khi chưa có khóa API: các bước LLM giảm cấp tất định (`LLM_NOT_CONFIGURED`).
    llm: LLMClient | None
    prompts: PromptLoader
    # Chỉ cho host API cố định (Crossref, OpenAlex, Semantic Scholar, Unpaywall, GROBID).
    http: httpx.AsyncClient
    # Mọi URL lấy từ dữ liệu người dùng hoặc metadata bên thứ ba (kiểm tra URL, giới hạn nhỏ).
    safe_http: SafeHttpClient
    # Tải bản mở ở S5 (URL từ metadata): giới hạn `max_source_bytes`, 60 s (preflight F08).
    source_http: SafeHttpClient
    # Giới hạn tốc độ theo host khi tìm và tải bản mở (arXiv, ACL Anthology, Unpaywall); một
    # bộ cho cả tiến trình, dùng chung giữa các lần chạy và các work S5 xử lý song song.
    source_limits: HostRateLimits
    # None: cache LLM theo tài liệu (`doc:<document_id>`); đánh giá đặt `eval:<dataset>@<hash>`.
    cache_namespace: str | None = None
    # None khi không cấu hình GROBID: PDF parse bằng pypdfium2 (cảnh báo `PDF_TEXT_FALLBACK`).
    grobid: GrobidClient | None = None
    # Mỗi lần gọi trả một gateway mới (ngắt mạch theo lần chạy; cache và giới hạn tốc độ dùng
    # chung). `open_deps` và `make_test_deps` luôn đặt; S3 coi None là lỗi lập trình (F44).
    metadata: Callable[[], MetadataGateway] | None = None
    # Embedding chunk (S6) và truy vấn (S7, A2) — ADR-012; NoEmbedder khi chưa cấu hình.
    embedder: Embedder = field(default_factory=NoEmbedder)
    # Vòng lặp agent A1/A2 (ADR-010); None khi chưa có khóa API (cùng điều kiện với `llm`).
    agents: AgentRunner | None = None


@asynccontextmanager
async def open_deps(
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    *,
    cache_mode: CacheMode = CacheMode.READ_WRITE,
    provider: LLMProvider | None = None,
    cache_namespace: str | None = None,
    metadata_ttl: bool = True,
    transport: httpx.AsyncBaseTransport | None = None,
) -> AsyncIterator[PipelineDeps]:
    """Dựng phụ thuộc thật; đóng client LLM rồi client HTTP khi thoát (kể cả khi lỗi).

    Tham số từ khóa chỉ bộ đánh giá dùng (spec §11): chế độ cache và namespace `eval:…`, provider
    thay Anthropic, metadata cache không TTL, `transport` cho mọi client HTTP (test không mạng).
    """
    async with AsyncExitStack() as stack:
        http = await stack.enter_async_context(
            httpx.AsyncClient(timeout=_HTTP_TIMEOUT_S, transport=transport)
        )
        if provider is None:
            provider = make_provider(settings)
        llm: LLMClient | None = None
        agents: AgentRunner | None = None
        if provider is not None:
            llm = make_llm_client(settings, session_factory, mode=cache_mode, provider=provider)
            agents = make_agent_runner(
                settings, session_factory, mode=cache_mode, provider=provider
            )
        if llm is not None:
            stack.push_async_callback(llm.aclose)  # đóng provider dùng chung một lần
        embedder: Embedder = NoEmbedder()
        client = make_embedder(settings)
        if client is not None:
            stack.push_async_callback(client.aclose)
            embedder = CachedEmbedder(
                client,
                PgCacheStore(session_factory),
                mode=cache_mode,
                dimensions=settings.embedding_dimensions,
                chunk_namespace=cache_namespace,
            )
        yield PipelineDeps(
            session_factory=session_factory,
            storage=make_storage(settings),
            settings=settings,
            llm=llm,
            prompts=PromptLoader(PROMPTS_ROOT),
            http=http,
            safe_http=SafeHttpClient(transport=transport),
            source_http=make_source_http(settings, transport=transport),
            source_limits=HostRateLimits(),
            cache_namespace=cache_namespace,
            grobid=make_grobid_client(settings, http),
            metadata=make_gateway_factory(
                settings, http, session_factory, ttl_enabled=metadata_ttl
            ),
            embedder=embedder,
            agents=agents,
        )


def make_source_http(
    settings: Settings,
    *,
    resolver: Resolver | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> SafeHttpClient:
    """Client chống SSRF để tải bản mở: tới `max_source_bytes`, tổng 60 s."""
    return SafeHttpClient(
        resolver=resolver,
        transport=transport,
        max_bytes=settings.max_source_bytes,
        total_timeout_s=SOURCE_TOTAL_TIMEOUT_S,
    )


def make_grobid_client(settings: Settings, http: httpx.AsyncClient) -> GrobidClient | None:
    """GROBID trên client HTTP dùng chung với timeout riêng; URL rỗng thì không dùng GROBID."""
    if not settings.grobid_url.strip():
        return None
    return GrobidClient(settings.grobid_url, http, timeout_s=settings.grobid_timeout_seconds)


def call_context(deps: PipelineDeps, info: RunInfo, stage: StageName) -> CallContext:
    """Ngữ cảnh cache và ghi log cho lời gọi LLM của một stage (preflight F11).

    Sản phẩm dùng namespace của tài liệu; bộ đánh giá đặt `deps.cache_namespace` và khi
    đó entry cache không gắn với tài liệu nào.
    """
    if deps.cache_namespace is not None:
        return CallContext(
            namespace=deps.cache_namespace,
            document_id=None,
            run_id=info.run_id,
            stage=stage.value,
        )
    return CallContext(
        namespace=doc_namespace(info.document_id),
        document_id=info.document_id,
        run_id=info.run_id,
        stage=stage.value,
    )
