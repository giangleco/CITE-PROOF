"""Backend lưu trữ S3-compatible (T-202): AWS S3, MinIO, Cloudflare R2.

Cùng hợp đồng với `LocalStorage`: khóa qua `validate_key`, `get` khóa không có ném
`FileNotFoundError`, xóa khóa không có là no-op, `delete_prefix` xóa đúng cây con
(`<prefix>/…`), `list_children` chỉ trả con trực tiếp. Mọi lỗi khác của S3 (mạng, quyền,
bucket không có, khóa xóa không được) thành `StorageError` (một `OSError`, như lỗi đĩa của
`LocalStorage`), thông điệp chỉ có thao tác và mã lỗi. Client boto3 là đồng bộ và
an toàn khi dùng từ nhiều luồng, nên mọi lệnh chạy trong `asyncio.to_thread` (như I/O
đĩa của `LocalStorage`). Không log khóa hay nội dung.
"""

import asyncio
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from botocore.exceptions import BotoCoreError, ClientError

from citeproof.storage import validate_key

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client
else:
    S3Client = Any

# `DeleteObjects` nhận tối đa 1000 khóa mỗi lần.
DELETE_BATCH = 1000
_MISSING_CODES = frozenset({"NoSuchKey", "404", "NotFound"})


class StorageError(OSError):
    """Lỗi của backend S3; thông điệp không chứa khóa, nội dung hay thông tin xác thực."""


def _code(exc: ClientError) -> str:
    return str(exc.response.get("Error", {}).get("Code") or "unknown")


def _guarded[T](operation: str, fn: Callable[[], T]) -> T:
    """Chạy `fn` (trong luồng riêng), đổi lỗi boto thành `StorageError`."""
    try:
        return fn()
    except ClientError as exc:
        raise StorageError(f"S3 {operation} lỗi: {_code(exc)}") from None
    except BotoCoreError as exc:
        raise StorageError(f"S3 {operation} lỗi: {type(exc).__name__}") from None


class S3Storage:
    def __init__(self, client: S3Client, bucket: str, prefix: str = "") -> None:
        self._client = client
        self._bucket = bucket
        self._prefix = validate_key(prefix) if prefix else ""

    def _key(self, key: str) -> str:
        validate_key(key)
        return f"{self._prefix}/{key}" if self._prefix else key

    async def put(self, key: str, data: bytes) -> None:
        full = self._key(key)

        def write() -> None:
            self._client.put_object(Bucket=self._bucket, Key=full, Body=data)

        await asyncio.to_thread(_guarded, "put", write)

    async def get(self, key: str) -> bytes:
        full = self._key(key)

        def read() -> bytes:
            try:
                response = self._client.get_object(Bucket=self._bucket, Key=full)
            except ClientError as exc:
                if _code(exc) in _MISSING_CODES:
                    raise FileNotFoundError("khóa lưu trữ không tồn tại") from None
                raise
            body: bytes = response["Body"].read()
            return body

        return await asyncio.to_thread(_guarded, "get", read)

    async def delete(self, key: str) -> None:
        full = self._key(key)

        def remove() -> None:
            self._client.delete_object(Bucket=self._bucket, Key=full)

        await asyncio.to_thread(_guarded, "delete", remove)

    def _keys_under(self, prefix: str) -> list[str]:
        keys: list[str] = []
        paginator = self._client.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=self._bucket, Prefix=prefix):
            keys.extend(item["Key"] for item in page.get("Contents", []) if "Key" in item)
        return keys

    async def delete_prefix(self, prefix: str) -> None:
        root = self._key(prefix) + "/"

        def remove() -> None:
            keys = self._keys_under(root)
            for start in range(0, len(keys), DELETE_BATCH):
                batch = keys[start : start + DELETE_BATCH]
                response = self._client.delete_objects(
                    Bucket=self._bucket,
                    Delete={"Objects": [{"Key": key} for key in batch], "Quiet": True},
                )
                # Quiet=True: khóa xóa lỗi trả về trong thân 200, không thành ngoại lệ.
                errors = response.get("Errors") or []
                if errors:
                    codes = sorted({str(item.get("Code") or "unknown") for item in errors})
                    raise StorageError(
                        f"S3 delete_prefix không xóa được {len(errors)} khóa: {', '.join(codes)}"
                    )

        await asyncio.to_thread(_guarded, "delete_prefix", remove)

    async def list_children(self, prefix: str) -> list[str]:
        root = self._key(prefix) + "/"

        def children() -> list[str]:
            names: set[str] = set()
            paginator = self._client.get_paginator("list_objects_v2")
            for page in paginator.paginate(Bucket=self._bucket, Prefix=root, Delimiter="/"):
                for common in page.get("CommonPrefixes", []):
                    value = common.get("Prefix", "")
                    names.add(value[len(root) :].rstrip("/"))
                for item in page.get("Contents", []):
                    names.add(item.get("Key", "")[len(root) :])
            names.discard("")
            return sorted(names)

        return await asyncio.to_thread(_guarded, "list_children", children)
