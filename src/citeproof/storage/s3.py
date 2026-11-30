"""Backend lưu trữ S3-compatible (T-202): AWS S3, MinIO, Cloudflare R2.

Cùng hợp đồng với `LocalStorage`: khóa qua `validate_key`, `get` khóa không có ném
`FileNotFoundError`, xóa khóa không có là no-op, `delete_prefix` xóa đúng cây con
(`<prefix>/…`), `list_children` chỉ trả con trực tiếp. Client boto3 là đồng bộ và
an toàn khi dùng từ nhiều luồng, nên mọi lệnh chạy trong `asyncio.to_thread` (như I/O
đĩa của `LocalStorage`). Không log khóa hay nội dung.
"""

import asyncio
from typing import TYPE_CHECKING, Any

from botocore.exceptions import ClientError

from citeproof.storage import validate_key

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client
else:
    S3Client = Any

# `DeleteObjects` nhận tối đa 1000 khóa mỗi lần.
DELETE_BATCH = 1000
_MISSING_CODES = frozenset({"NoSuchKey", "404", "NotFound"})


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
        await asyncio.to_thread(self._client.put_object, Bucket=self._bucket, Key=full, Body=data)

    async def get(self, key: str) -> bytes:
        full = self._key(key)

        def read() -> bytes:
            try:
                response = self._client.get_object(Bucket=self._bucket, Key=full)
            except ClientError as exc:
                if exc.response.get("Error", {}).get("Code") in _MISSING_CODES:
                    raise FileNotFoundError("khóa lưu trữ không tồn tại") from None
                raise
            body: bytes = response["Body"].read()
            return body

        return await asyncio.to_thread(read)

    async def delete(self, key: str) -> None:
        full = self._key(key)
        await asyncio.to_thread(self._client.delete_object, Bucket=self._bucket, Key=full)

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
                self._client.delete_objects(
                    Bucket=self._bucket,
                    Delete={"Objects": [{"Key": key} for key in batch], "Quiet": True},
                )

        await asyncio.to_thread(remove)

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

        return await asyncio.to_thread(children)
