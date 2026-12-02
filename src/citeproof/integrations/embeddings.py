"""Embedding qua endpoint `/v1/embeddings` tương thích OpenAI (chức năng #1, ADR-012).

Chạy được với Ollama (`bge-m3`), FPT AI Factory, OpenAI (`dimensions=1024`), Gemini... Mỗi
vector phải đúng `EMBEDDING_DIM` (1024, số chiều của `source_chunks.embedding`), sai thì lỗi
cấu hình (`InternalError`). Lỗi SDK được đổi như provider LLM: 429/5xx/mạng → `RetryableError`,
còn lại → `ExternalServiceError`; thông điệp chỉ có định danh, tên lớp lỗi và mã HTTP, không bao
giờ có văn bản đầu vào hay thân phản hồi.
"""

from collections.abc import Awaitable, Sequence

import httpx
import openai

from citeproof.core.errors import ExternalServiceError, InternalError, RetryableError
from citeproof.core.settings import Settings, base_url_authority
from citeproof.db.models.sources import EMBEDDING_DIM

__all__ = ["OpenAICompatibleEmbedder", "embedding_identity", "make_embedder"]


def embedding_identity(settings: Settings) -> str | None:
    """`openai_compatible:<host[:port]>` của endpoint embedding; None khi chưa cấu hình."""
    if not settings.embedding_configured or settings.embedding_base_url is None:
        return None
    return f"openai_compatible:{base_url_authority(settings.embedding_base_url)}"


class OpenAICompatibleEmbedder:
    def __init__(
        self,
        *,
        client: openai.AsyncOpenAI,
        name: str,
        model: str,
        dimensions: int | None,
        batch_size: int,
    ) -> None:
        self._client = client
        self.name = name
        self.model = model
        self._dimensions = dimensions
        self._batch_size = max(1, batch_size)

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """Một vector cho mỗi văn bản, cùng thứ tự đầu vào; gửi theo lô `batch_size`."""
        vectors: list[list[float]] = []
        for start in range(0, len(texts), self._batch_size):
            batch = list(texts[start : start + self._batch_size])
            response = await self._mapped(
                self._client.embeddings.create(
                    model=self.model,
                    input=batch,
                    dimensions=self._dimensions if self._dimensions else openai.omit,
                    encoding_format="float",
                )
            )
            # Gemini bỏ trường `index` khi bằng 0 (mặc định proto3) → SDK trả None.
            ordered = sorted(response.data, key=lambda item: item.index or 0)
            if len(ordered) != len(batch):
                raise InternalError(f"{self.name}: số vector không khớp số văn bản")
            for item in ordered:
                if len(item.embedding) != EMBEDDING_DIM:
                    raise InternalError(
                        f"{self.name}: vector {len(item.embedding)} chiều, cần {EMBEDDING_DIM}"
                    )
                vectors.append([float(value) for value in item.embedding])
        return vectors

    async def aclose(self) -> None:
        await self._client.close()

    async def _mapped[T](self, call: Awaitable[T]) -> T:
        try:
            return await call
        except openai.RateLimitError as exc:
            raise RetryableError(self._describe(exc, exc.status_code)) from exc
        except openai.APIConnectionError as exc:  # gồm cả APITimeoutError
            raise RetryableError(self._describe(exc, None)) from exc
        except openai.APIStatusError as exc:
            if exc.status_code >= 500:
                raise RetryableError(self._describe(exc, exc.status_code)) from exc
            raise ExternalServiceError(self._describe(exc, exc.status_code)) from exc
        except openai.APIError as exc:
            raise ExternalServiceError(self._describe(exc, None)) from exc
        except httpx.TransportError as exc:
            raise RetryableError(self._describe(exc, None)) from exc

    def _describe(self, exc: Exception, status: int | None) -> str:
        return f"{self.name} {type(exc).__name__} status={status}"


def make_embedder(settings: Settings) -> OpenAICompatibleEmbedder | None:
    """Embedder theo cấu hình; None khi chưa đặt `CITEPROOF_EMBEDDING_BASE_URL`."""
    name = embedding_identity(settings)
    if name is None or settings.embedding_base_url is None:
        return None
    key = settings.embedding_api_key.get_secret_value() if settings.embedding_api_key else ""
    client = openai.AsyncOpenAI(
        base_url=settings.embedding_base_url,
        api_key=key or "not-needed",
        timeout=settings.embedding_timeout_seconds,
        max_retries=settings.embedding_max_retries,
    )
    return OpenAICompatibleEmbedder(
        client=client,
        name=name,
        model=settings.embedding_model,
        dimensions=settings.embedding_dimensions,
        batch_size=settings.embedding_batch_size,
    )
