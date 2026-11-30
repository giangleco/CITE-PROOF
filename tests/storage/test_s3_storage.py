"""Cấu hình backend S3 và hành vi riêng của S3 (T-202)."""

import os
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import boto3
import pytest
from moto import mock_aws
from pydantic import ValidationError

from citeproof.core.settings import Settings
from citeproof.storage import LocalStorage, make_storage
from citeproof.storage.s3 import S3Storage


def _s3_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {"storage_backend": "s3", "s3_bucket": "citeproof", **overrides}
    return Settings(_env_file=None, **values)


def test_s3_backend_requires_bucket() -> None:
    with pytest.raises(ValidationError, match="CITEPROOF_S3_BUCKET"):
        Settings(_env_file=None, storage_backend="s3")


@pytest.mark.parametrize("prefix", ["../x", "/abs", "a//b", "a/"])
def test_s3_prefix_must_be_a_valid_key(prefix: str) -> None:
    with pytest.raises(ValidationError, match="CITEPROOF_S3_PREFIX"):
        _s3_settings(s3_prefix=prefix)


def test_make_storage_local_default(tmp_path: Path) -> None:
    storage = make_storage(Settings(_env_file=None, storage_dir=tmp_path))
    assert isinstance(storage, LocalStorage)


class _FakeBoto:
    def __init__(self) -> None:
        self.calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    def client(self, *args: Any, **kwargs: Any) -> object:
        self.calls.append((args, kwargs))
        return object()


def test_make_storage_s3_uses_endpoint_region_style_and_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _FakeBoto()
    monkeypatch.setattr(boto3, "client", fake.client)
    storage = make_storage(
        _s3_settings(
            s3_endpoint_url="http://minio:9000",
            s3_region="auto",
            s3_access_key_id="AKIA-test",
            s3_secret_access_key="secret-test",
            s3_addressing_style="path",
            s3_prefix="pilot",
        )
    )
    assert isinstance(storage, S3Storage)
    (args, kwargs) = fake.calls[0]
    assert args == ("s3",)
    assert kwargs["endpoint_url"] == "http://minio:9000"
    assert kwargs["region_name"] == "auto"
    assert kwargs["aws_access_key_id"] == "AKIA-test"
    assert kwargs["aws_secret_access_key"] == "secret-test"
    config = kwargs["config"]
    assert config.s3["addressing_style"] == "path"
    assert config.retries["max_attempts"] == 3


def test_s3_without_keys_uses_default_credential_chain(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeBoto()
    monkeypatch.setattr(boto3, "client", fake.client)
    make_storage(_s3_settings())
    (_, kwargs) = fake.calls[0]
    assert "aws_access_key_id" not in kwargs
    assert "aws_secret_access_key" not in kwargs
    assert "endpoint_url" not in kwargs


@pytest.fixture
def s3_client() -> Iterator[Any]:
    with mock_aws():
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket="bkt")
        yield client


async def test_objects_live_under_prefix(s3_client: Any) -> None:
    client = s3_client
    storage = S3Storage(client, "bkt", prefix="pilot")
    await storage.put("documents/u/d/original.pdf", b"x")
    keys = [item["Key"] for item in client.list_objects_v2(Bucket="bkt")["Contents"]]
    assert keys == ["pilot/documents/u/d/original.pdf"]


async def test_delete_prefix_paginates_over_1000_objects(s3_client: Any) -> None:
    client = s3_client
    storage = S3Storage(client, "bkt")
    for index in range(1001):
        client.put_object(Bucket="bkt", Key=f"sources/open/{index}.pdf", Body=b"x")
    client.put_object(Bucket="bkt", Key="sources/keep.pdf", Body=b"x")
    await storage.delete_prefix("sources/open")
    remaining = [item["Key"] for item in client.list_objects_v2(Bucket="bkt").get("Contents", [])]
    assert remaining == ["sources/keep.pdf"]


@pytest.mark.s3
@pytest.mark.skipif(os.environ.get("CITEPROOF_LIVE_S3") != "1", reason="cần CITEPROOF_LIVE_S3=1")
async def test_live_bucket_roundtrip() -> None:
    """`docker compose --profile s3 up -d s3` (SeaweedFS), đặt CITEPROOF_S3_*; bucket có sẵn."""
    settings = Settings()
    storage = make_storage(settings)
    assert isinstance(storage, S3Storage)
    folder = f"live-check/{uuid.uuid4().hex}"
    await storage.put(f"{folder}/x.bin", b"citeproof")
    try:
        assert await storage.get(f"{folder}/x.bin") == b"citeproof"
        assert await storage.list_children(folder) == ["x.bin"]
    finally:
        await storage.delete_prefix(folder)
    assert await storage.list_children(folder) == []
