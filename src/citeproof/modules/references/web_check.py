"""Tài liệu web: URL còn hoạt động không, có bản lưu trữ archive.org không (FR-15, T-303).

URL lấy từ bài của người dùng, nên chỉ tải qua `SafeHttpClient` (chặn SSRF: IP nội bộ, địa
chỉ metadata đám mây, scheme lạ). Không bao giờ ghi log URL hay câu trả lời. Tra archive.org
khi `web_archive_lookup` bật (mặc định từ 30/11/2026) và chỉ cho URL qua được kiểm tra SSRF.
"""

import json
from urllib.parse import urlencode, urlsplit

from citeproof.integrations.http_safe import (
    FetchError,
    FetchFailedError,
    SafeHttpClient,
    UnsafeUrlError,
)

ARCHIVE_API = "https://archive.org/wayback/available"
_ARCHIVE_HOST = "web.archive.org"
_FETCH_ERRORS = (UnsafeUrlError, FetchError, FetchFailedError)


# Chỉ các mã này chứng minh trang không còn ở địa chỉ đó.
_DEAD_STATUSES = frozenset({404, 410})


async def check_url(safe_http: SafeHttpClient, url: str) -> bool | None:
    """2xx/3xx → True; 404 và 410 → False; mã khác → None.

    Báo cáo gợi ý người dùng sửa liên kết khi False, nên chỉ trả False khi trang chắc chắn không
    còn. 403 (chặn bot), 429 (giới hạn tốc độ), 401/406 (máy chủ từ chối client không có
    User-Agent) và 5xx (lỗi máy chủ tạm thời) là "chưa rõ" (None), như URL không an toàn hoặc
    lỗi mạng.
    """
    alive, _ = await _check(safe_http, url)
    return alive


async def _check(safe_http: SafeHttpClient, url: str) -> tuple[bool | None, bool]:
    """(còn hoạt động, URL có qua được kiểm tra SSRF không)."""
    try:
        response = await safe_http.get(url)
    except UnsafeUrlError:
        return None, False
    except (FetchError, FetchFailedError):
        return None, True
    status = response.status_code
    if 200 <= status < 400:
        return True, True
    return (False if status in _DEAD_STATUSES else None), True


async def check_web_reference(
    safe_http: SafeHttpClient, url: str, *, archive: bool
) -> tuple[bool | None, str | None]:
    """URL còn hoạt động không và bản lưu archive.org (khi `archive`).

    URL bị chặn (IP nội bộ, metadata đám mây, scheme lạ) không được gửi tới archive.org: địa
    chỉ nội bộ không có bản lưu công khai, và không có lý do để chuyển nó ra ngoài.
    """
    alive, public = await _check(safe_http, url)
    archived = await archive_lookup(safe_http, url) if archive and public else None
    return alive, archived


async def archive_lookup(safe_http: SafeHttpClient, url: str) -> str | None:
    """URL bản lưu gần nhất trên web.archive.org; không có hoặc tra lỗi → None."""
    try:
        response = await safe_http.get(f"{ARCHIVE_API}?{urlencode({'url': url})}")
    except _FETCH_ERRORS:
        return None
    if response.status_code != 200 or response.truncated:
        return None
    try:
        data = json.loads(response.body)
    except ValueError:
        return None
    snapshots = data.get("archived_snapshots") if isinstance(data, dict) else None
    closest = snapshots.get("closest") if isinstance(snapshots, dict) else None
    if not isinstance(closest, dict) or closest.get("available") is not True:
        return None
    snapshot = closest.get("url")
    if not isinstance(snapshot, str):
        return None
    try:
        parts = urlsplit(snapshot)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or parts.hostname != _ARCHIVE_HOST:
        return None
    return snapshot
