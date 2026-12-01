"""Thu thập OAI-PMH vào `oai_records` (chức năng #2, PR10b); chạy bằng `cli harvest-oai`.

- Một lượt cho mỗi endpoint tại một thời điểm (`pg_try_advisory_lock`); lượt chồng lên thì bỏ qua.
- Mỗi trang: `ListRecords` (`metadataPrefix=oai_dc`, `from=<mốc lần trước>` theo UTC khi bắt
  đầu danh sách mới, hoặc `resumptionToken` đang dở), upsert theo `(endpoint, identifier)`, ghi
  bản ghi bị xóa, rồi lưu tiến độ ngay (dừng giữa chừng thì lần sau chạy tiếp từ token).
- Mốc `from` chỉ tiến khi danh sách chạy xong và bằng `responseDate` của trang đầu danh sách
  (OJS không trả theo thứ tự datestamp, nên datestamp lớn nhất đã thấy không phải mốc an toàn).
- Token hết hạn (`badResumptionToken`): bỏ token, bắt đầu lại từ mốc đã xong.
- Lỗi tạm thời (mạng, 429, 5xx) thử lại tối đa `RETRIES` lần, theo `Retry-After` khi có.
- Ngủ `delay_s` giữa hai trang (VJOL đặt `Crawl-delay: 5`). User-Agent của ứng dụng.
- Theo chuyển hướng trong cùng host (tối đa `MAX_REDIRECTS`); bản ghi và tiến độ vẫn gắn với
  endpoint đã cấu hình.
"""

import asyncio
import hashlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from citeproof.core.errors import ExternalServiceError, RetryableError
from citeproof.db.models import OaiHarvestState, OaiRecord
from citeproof.integrations.metadata.base import parse_retry_after, user_agent
from citeproof.integrations.oai_pmh import (
    OaiBadResumptionTokenError,
    OaiPage,
    OaiRecordData,
    oai_title_key,
    parse_list_records,
)

TIMEOUT_S = 60.0
RETRIES = 3
# OJS chuyển hướng endpoint sang đường dẫn có `/` cuối và mã ngôn ngữ (VJOL: 2 lần).
MAX_REDIRECTS = 5
Sleep = Callable[[float], Awaitable[None]]


@dataclass(frozen=True)
class HarvestStats:
    pages: int
    # Bản ghi còn sống đã ghi; bản ghi bị xóa đếm riêng.
    upserted: int
    deleted: int
    # Lượt khác đang thu thập endpoint này: lượt này không làm gì.
    skipped: bool = False


def lock_key(endpoint: str) -> int:
    """Khóa advisory 64 bit ổn định cho một endpoint."""
    return int.from_bytes(hashlib.sha256(endpoint.encode()).digest()[:8], "big", signed=True)


def _values(record: OaiRecordData) -> dict[str, object]:
    titles = record.titles
    return {
        "endpoint": record.endpoint,
        "identifier": record.identifier,
        "datestamp": record.datestamp,
        "deleted": record.deleted,
        "title": titles[0] if titles else None,
        "title_norm": oai_title_key(titles[0]) if titles else None,
        "alt_title": titles[1] if len(titles) > 1 else None,
        "alt_title_norm": oai_title_key(titles[1]) if len(titles) > 1 else None,
        "authors": record.authors,
        "year": record.year,
        "venue": record.venue,
        "doi": record.doi,
        "article_url": record.article_url,
        "galley_urls": record.galley_urls,
        "language": record.language,
    }


def _redirect_target(current: httpx.URL, response: httpx.Response) -> httpx.URL:
    """Đích chuyển hướng, chỉ trong cùng host và không hạ https xuống http."""
    target = current.join(response.headers["Location"])
    if target.host != current.host or target.scheme not in (current.scheme, "https"):
        raise ExternalServiceError("Nguồn OAI-PMH chuyển hướng sang host khác.")
    return target


async def _fetch_once(
    http: httpx.AsyncClient, endpoint: str, params: dict[str, str], headers: dict[str, str]
) -> bytes:
    url = httpx.URL(endpoint).copy_merge_params(params)
    for _ in range(MAX_REDIRECTS + 1):
        try:
            response = await http.get(url, headers=headers, timeout=httpx.Timeout(TIMEOUT_S))
        except httpx.TransportError as exc:
            raise RetryableError("Nguồn OAI-PMH tạm thời không truy cập được.") from exc
        if not response.is_redirect:
            break
        url = _redirect_target(url, response)
    else:
        raise ExternalServiceError("Nguồn OAI-PMH chuyển hướng quá nhiều lần.")
    if response.status_code == 429 or response.status_code >= 500:
        raise RetryableError(
            f"Nguồn OAI-PMH tạm thời lỗi (HTTP {response.status_code}).",
            retry_after=parse_retry_after(response.headers.get("Retry-After")),
        )
    if response.status_code != 200:
        raise ExternalServiceError(f"Nguồn OAI-PMH trả lỗi HTTP {response.status_code}.")
    return response.content


async def _fetch(
    http: httpx.AsyncClient,
    endpoint: str,
    params: dict[str, str],
    headers: dict[str, str],
    *,
    delay_s: float,
    sleep: Sleep,
) -> OaiPage:
    for attempt in range(1, RETRIES + 1):
        try:
            body = await _fetch_once(http, endpoint, params, headers)
        except RetryableError as exc:
            if attempt == RETRIES:
                raise
            wait = exc.retry_after if exc.retry_after is not None else delay_s * 2**attempt
            await sleep(wait)
            continue
        return parse_list_records(body, endpoint=endpoint)
    raise AssertionError("unreachable")


async def _save_page(
    session_factory: async_sessionmaker[AsyncSession],
    endpoint: str,
    page: OaiPage,
    *,
    list_start: datetime | None,
) -> None:
    async with session_factory() as session, session.begin():
        if page.records:
            stmt = insert(OaiRecord).values([_values(r) for r in page.records])
            updated: dict[str, Any] = {
                key: stmt.excluded[key]
                for key in _values(page.records[0])
                if key not in ("endpoint", "identifier")
            }
            updated["updated_at"] = func.now()
            await session.execute(
                stmt.on_conflict_do_update(index_elements=["endpoint", "identifier"], set_=updated)
            )
        state = await session.get(OaiHarvestState, endpoint, with_for_update=True)
        if state is None:
            state = OaiHarvestState(endpoint=endpoint)
            session.add(state)
        if page.token:
            state.resumption_token = page.token
            state.list_started_at = list_start
        else:  # danh sách xong: mốc lần sau là thời điểm bắt đầu danh sách này
            state.last_datestamp = list_start or page.response_date or state.last_datestamp
            state.resumption_token = None
            state.list_started_at = None


async def _reset_token(session_factory: async_sessionmaker[AsyncSession], endpoint: str) -> None:
    async with session_factory() as session, session.begin():
        state = await session.get(OaiHarvestState, endpoint, with_for_update=True)
        if state is not None:
            state.resumption_token = None
            state.list_started_at = None


async def harvest(
    session_factory: async_sessionmaker[AsyncSession],
    http: httpx.AsyncClient,
    endpoint: str,
    *,
    delay_s: float,
    max_pages: int | None = None,
    contact_email: str | None = None,
    sleep: Sleep = asyncio.sleep,
) -> HarvestStats:
    """Thu thập `endpoint` đến hết danh sách (hoặc `max_pages` trang); trả số liệu."""
    async with session_factory() as lock_session:
        locked = await lock_session.scalar(select(func.pg_try_advisory_lock(lock_key(endpoint))))
        await lock_session.commit()
        if not locked:
            return HarvestStats(pages=0, upserted=0, deleted=0, skipped=True)
        try:
            return await _harvest_locked(
                session_factory,
                http,
                endpoint,
                delay_s=delay_s,
                max_pages=max_pages,
                headers={"User-Agent": user_agent(contact_email)},
                sleep=sleep,
            )
        finally:
            await lock_session.scalar(select(func.pg_advisory_unlock(lock_key(endpoint))))
            await lock_session.commit()


async def _harvest_locked(
    session_factory: async_sessionmaker[AsyncSession],
    http: httpx.AsyncClient,
    endpoint: str,
    *,
    delay_s: float,
    max_pages: int | None,
    headers: dict[str, str],
    sleep: Sleep,
) -> HarvestStats:
    async with session_factory() as session:
        state = await session.get(OaiHarvestState, endpoint)
        token = state.resumption_token if state else None
        since = state.last_datestamp if state else None
        list_start = state.list_started_at if state else None
    pages = upserted = deleted = 0
    restarted = False
    while max_pages is None or pages < max_pages:
        if pages:
            await sleep(delay_s)
        params = {"verb": "ListRecords"}
        if token:
            params["resumptionToken"] = token
        else:
            params["metadataPrefix"] = "oai_dc"
            if since is not None:
                params["from"] = since.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        try:
            page = await _fetch(http, endpoint, params, headers, delay_s=delay_s, sleep=sleep)
        except OaiBadResumptionTokenError:
            if not token or restarted:
                raise
            restarted = True
            await _reset_token(session_factory, endpoint)
            token = None
            list_start = None
            continue
        if not token:  # trang đầu của một danh sách mới
            list_start = page.response_date
        await _save_page(session_factory, endpoint, page, list_start=list_start)
        pages += 1
        deleted += sum(1 for r in page.records if r.deleted)
        upserted += sum(1 for r in page.records if not r.deleted)
        token = page.token
        if not token:
            break
    return HarvestStats(pages=pages, upserted=upserted, deleted=deleted)
