"""Hợp đồng `Storage` dùng chung cho mọi backend (T-202): local và S3-compatible."""

from collections.abc import Iterator
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

from citeproof.storage import LocalStorage, Storage
from citeproof.storage.s3 import S3Storage

BUCKET = "citeproof-test"


@pytest.fixture(params=["local", "s3"])
def storage(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Storage]:
    if request.param == "local":
        yield LocalStorage(tmp_path)
        return
    with mock_aws():
        client = boto3.client(
            "s3",
            region_name="us-east-1",
            aws_access_key_id="test",
            aws_secret_access_key="test",
        )
        client.create_bucket(Bucket=BUCKET)
        yield S3Storage(client, BUCKET, prefix="pilot")


async def test_put_get_roundtrip(storage: Storage) -> None:
    await storage.put("documents/u/d/original.pdf", b"%PDF-1.7")
    assert await storage.get("documents/u/d/original.pdf") == b"%PDF-1.7"


async def test_put_overwrites(storage: Storage) -> None:
    await storage.put("a/b.bin", b"old")
    await storage.put("a/b.bin", b"new")
    assert await storage.get("a/b.bin") == b"new"


async def test_get_missing_raises_file_not_found(storage: Storage) -> None:
    with pytest.raises(FileNotFoundError):
        await storage.get("khong/co.bin")


async def test_delete_then_get_raises_and_second_delete_is_noop(storage: Storage) -> None:
    await storage.put("a/b.bin", b"x")
    await storage.delete("a/b.bin")
    with pytest.raises(FileNotFoundError):
        await storage.get("a/b.bin")
    await storage.delete("a/b.bin")


async def test_delete_prefix_removes_subtree_only(storage: Storage) -> None:
    for key in ("documents/u/d1/original.pdf", "documents/u/d1/parsed/x.json", "documents/u/d2/x"):
        await storage.put(key, b"x")
    await storage.delete_prefix("documents/u/d1")
    assert await storage.get("documents/u/d2/x") == b"x"
    for key in ("documents/u/d1/original.pdf", "documents/u/d1/parsed/x.json"):
        with pytest.raises(FileNotFoundError):
            await storage.get(key)
    await storage.delete_prefix("khong/co")


async def test_delete_prefix_does_not_touch_sibling_with_same_start(storage: Storage) -> None:
    await storage.put("documents/u/d1/x", b"x")
    await storage.put("documents/u/d10/y", b"y")
    await storage.delete_prefix("documents/u/d1")
    assert await storage.get("documents/u/d10/y") == b"y"


async def test_list_children_immediate_only(storage: Storage) -> None:
    await storage.put("a/b/c.txt", b"1")
    await storage.put("a/b/e/f.txt", b"2")
    await storage.put("a/d.txt", b"3")
    assert await storage.list_children("a") == ["b", "d.txt"]


async def test_list_children_missing_prefix_is_empty(storage: Storage) -> None:
    assert await storage.list_children("documents/khac") == []


@pytest.mark.parametrize("key", ["../x", "a/../b", "/abs", "a//b", ""])
async def test_invalid_key_rejected(storage: Storage, key: str) -> None:
    with pytest.raises(ValueError):
        await storage.put(key, b"x")
