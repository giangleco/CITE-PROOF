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


async def test_s3_errors_surface_as_oserror_not_missing(s3_client: Any) -> None:
    storage = S3Storage(s3_client, "khong-co-bucket")
    with pytest.raises(OSError) as exc:
        await storage.get("a/b.bin")
    assert not isinstance(exc.value, FileNotFoundError)
    with pytest.raises(OSError):
        await storage.put("a/b.bin", b"x")
    with pytest.raises(OSError):
        await storage.delete_prefix("a")


async def test_unreachable_endpoint_is_oserror() -> None:
    from botocore.config import Config

    client = boto3.client(
        "s3",
        endpoint_url="http://127.0.0.1:1",
        region_name="us-east-1",
        aws_access_key_id="x",
        aws_secret_access_key="y",
        config=Config(connect_timeout=1, retries={"max_attempts": 1}),
    )
    with pytest.raises(OSError):
        await S3Storage(client, "bkt").put("a/b.bin", b"x")


class _PartialDeleteClient:
    """Liệt kê hai khóa; `delete_objects` trả 200 nhưng một khóa bị từ chối."""

    def get_paginator(self, _name: str) -> Any:
        class _Pages:
            def paginate(self, **_: Any) -> list[dict[str, Any]]:
                return [{"Contents": [{"Key": "p/a"}, {"Key": "p/b"}]}]

        return _Pages()

    def delete_objects(self, **_: Any) -> dict[str, Any]:
        return {"Deleted": [{"Key": "p/a"}], "Errors": [{"Key": "p/b", "Code": "AccessDenied"}]}


async def test_delete_prefix_raises_when_some_keys_are_not_deleted() -> None:
    storage = S3Storage(_PartialDeleteClient(), "bkt")  # type: ignore[arg-type]
    with pytest.raises(OSError, match="AccessDenied"):
        await storage.delete_prefix("p")


def test_custom_endpoint_relaxes_checksums_and_sets_timeouts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _FakeBoto()
    monkeypatch.setattr(boto3, "client", fake.client)
    make_storage(_s3_settings(s3_endpoint_url="http://s3:8333"))
    config = fake.calls[0][1]["config"]
    assert config.request_checksum_calculation == "when_required"
    assert config.response_checksum_validation == "when_required"
    assert config.connect_timeout == 5
    assert config.read_timeout == 30


def test_aws_keeps_default_checksums(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeBoto()
    monkeypatch.setattr(boto3, "client", fake.client)
    make_storage(_s3_settings())
    config = fake.calls[0][1]["config"]
    assert config.request_checksum_calculation is None
    assert config.connect_timeout == 5


@pytest.mark.parametrize(
    "keys",
    [
        {"s3_access_key_id": "AKIA"},
        {"s3_secret_access_key": "secret"},
        {"s3_access_key_id": "AKIA", "s3_secret_access_key": ""},
        {"s3_access_key_id": "  ", "s3_secret_access_key": "secret"},
    ],
)
def test_partial_or_blank_credentials_rejected(keys: dict[str, str]) -> None:
    with pytest.raises(ValidationError) as exc:
        _s3_settings(**keys)
    text = str(exc.value)
    assert "CITEPROOF_S3_ACCESS_KEY_ID" in text
    assert "CITEPROOF_S3_SECRET_ACCESS_KEY" in text
