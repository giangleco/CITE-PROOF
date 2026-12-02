"""Client embedding tương thích OpenAI (chức năng #1, ADR-012)."""

import json
from typing import Any

import httpx
import openai
import pytest
from pydantic import ValidationError

from citeproof.core.errors import ExternalServiceError, InternalError, RetryableError
from citeproof.core.settings import Settings
from citeproof.integrations.embeddings import (
    OpenAICompatibleEmbedder,
    embedding_identity,
    make_embedder,
)
from tests.pilot import PILOT_REQUIRED

DIM = 1024


def _vector(seed: int) -> list[float]:
    return [float(seed)] + [0.0] * (DIM - 1)


class _Api:
    def __init__(self, *, status: int = 200, dim: int = DIM, omit_zero_index: bool = False) -> None:
        self.status = status
        self.dim = dim
        self.omit_zero_index = omit_zero_index
        self.requests: list[dict[str, Any]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.requests.append(body)
        if self.status != 200:
            return httpx.Response(self.status, json={"error": {"message": "secret-input"}})
        data = [
            {
                "object": "embedding",
                "index": i,
                "embedding": [float(len(t))] + [0.0] * (self.dim - 1),
            }
            for i, t in enumerate(body["input"])
        ]
        if self.omit_zero_index:
            # Gemini (cổng tương thích OpenAI) bỏ trường `index` khi bằng 0 (mặc định proto3).
            del data[0]["index"]
        data.reverse()  # API không bảo đảm thứ tự: client phải xếp theo `index`
        return httpx.Response(
            200,
            json={"object": "list", "data": data, "model": body["model"], "usage": {}},
        )


def _embedder(api: _Api, **kwargs: Any) -> OpenAICompatibleEmbedder:
    client = openai.AsyncOpenAI(
        base_url="https://emb.example.org/v1",
        api_key="k",
        max_retries=0,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(api)),
    )
    values: dict[str, Any] = {"model": "bge-m3", "dimensions": None, "batch_size": 32, **kwargs}
    return OpenAICompatibleEmbedder(
        client=client, name="openai_compatible:emb.example.org", **values
    )


async def test_embed_batches_preserve_order() -> None:
    api = _Api()
    texts = ["x" * (i + 1) for i in range(70)]
    vectors = await _embedder(api).embed(texts)
    assert len(api.requests) == 3
    assert [len(r["input"]) for r in api.requests] == [32, 32, 6]
    assert [v[0] for v in vectors] == [float(len(t)) for t in texts]
    assert all(len(v) == DIM for v in vectors)


async def test_missing_zero_index_treated_as_first() -> None:
    api = _Api(omit_zero_index=True)
    texts = ["x" * (i + 1) for i in range(5)]
    vectors = await _embedder(api).embed(texts)
    assert [v[0] for v in vectors] == [float(len(t)) for t in texts]


async def test_dimensions_sent_only_when_configured() -> None:
    api = _Api()
    await _embedder(api).embed(["a"])
    await _embedder(api, dimensions=DIM).embed(["a"])
    assert "dimensions" not in api.requests[0]
    assert api.requests[1]["dimensions"] == DIM
    assert api.requests[0]["encoding_format"] == "float"


async def test_wrong_dimension_raises() -> None:
    with pytest.raises(InternalError):
        await _embedder(_Api(dim=768)).embed(["a"])


async def test_empty_input_makes_no_request() -> None:
    api = _Api()
    assert await _embedder(api).embed([]) == []
    assert api.requests == []


@pytest.mark.parametrize(("status", "error"), [(429, RetryableError), (503, RetryableError)])
async def test_retryable_statuses(status: int, error: type[Exception]) -> None:
    with pytest.raises(error):
        await _embedder(_Api(status=status)).embed(["nội dung bí mật"])


async def test_auth_error_does_not_leak_input() -> None:
    with pytest.raises(ExternalServiceError) as exc:
        await _embedder(_Api(status=401)).embed(["nội dung bí mật"])
    assert not isinstance(exc.value, RetryableError)
    assert "bí mật" not in str(exc.value) and "secret-input" not in str(exc.value)


def test_settings_embedding_configured() -> None:
    assert Settings(_env_file=None).embedding_configured is False
    settings = Settings(_env_file=None, embedding_base_url="http://localhost:11434/v1")
    assert settings.embedding_configured is True
    assert settings.embedding_model == "bge-m3"
    assert embedding_identity(settings) == "openai_compatible:localhost:11434"
    assert embedding_identity(Settings(_env_file=None)) is None
    assert make_embedder(Settings(_env_file=None)) is None
    assert isinstance(make_embedder(settings), OpenAICompatibleEmbedder)


def test_embedding_base_url_must_have_host() -> None:
    with pytest.raises(ValidationError, match="embedding_base_url"):
        Settings(_env_file=None, embedding_base_url="not a url")


def test_pilot_requires_embedding_provider_name_when_configured() -> None:
    with pytest.raises(ValidationError) as exc:
        Settings(
            _env_file=None,
            env="pilot",
            embedding_base_url="https://emb.example.org/v1",
            **PILOT_REQUIRED,
        )
    assert "CITEPROOF_EMBEDDING_PROVIDER_NAME" in str(exc.value)
    assert "CITEPROOF_EMBEDDING_PROVIDER_POLICY_URL" in str(exc.value)
    Settings(_env_file=None, env="pilot", **PILOT_REQUIRED)  # chưa cấu hình: không bắt buộc
