"""Thu thập OAI-PMH vào `oai_records` (chức năng #2, PR10b); chạy bằng `cli harvest-oai`.

Mỗi trang: `ListRecords` (`metadataPrefix=oai_dc`, `from=<datestamp lớn nhất đã lưu>` khi bắt
đầu mới, hoặc `resumptionToken` đang dở), upsert bản ghi theo `(endpoint, identifier)`, đánh
dấu bản ghi bị xóa, rồi lưu tiến độ ngay (dừng giữa chừng thì lần sau chạy tiếp từ token). Ngủ
`delay_s` giữa hai trang (VJOL đặt `Crawl-delay: 5`). User-Agent của ứng dụng, không giả bot.
"""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import httpx
from sqlalchemy import func
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from citeproof.core.errors import ExternalServiceError, RetryableError
from citeproof.db.models import OaiHarvestState, OaiRecord
from citeproof.integrations.metadata.base import user_agent
from citeproof.integrations.oai_pmh import OaiRecordData, oai_title_key, parse_list_records

TIMEOUT_S = 60.0
Sleep = Callable[[float], Awaitable[None]]


@dataclass(frozen=True)
class HarvestStats:
    pages: int
    # Bản ghi còn sống đã ghi; bản ghi bị xóa đếm riêng.
    upserted: int
    deleted: int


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


async def _fetch(
    http: httpx.AsyncClient, endpoint: str, params: dict[str, str], headers: dict[str, str]
) -> bytes:
    try:
        response = await http.get(
            endpoint, params=params, headers=headers, timeout=httpx.Timeout(TIMEOUT_S)
        )
    except httpx.TransportError as exc:
        raise RetryableError("Nguồn OAI-PMH tạm thời không truy cập được.") from exc
    if response.status_code == 429 or response.status_code >= 500:
        raise RetryableError(f"Nguồn OAI-PMH tạm thời lỗi (HTTP {response.status_code}).")
    if response.status_code != 200:
        raise ExternalServiceError(f"Nguồn OAI-PMH trả lỗi HTTP {response.status_code}.")
    return response.content


async def _save_page(
    session_factory: async_sessionmaker[AsyncSession],
    endpoint: str,
    records: list[OaiRecordData],
    token: str | None,
) -> None:
    async with session_factory() as session, session.begin():
        if records:
            stmt = insert(OaiRecord).values([_values(r) for r in records])
            updated: dict[str, Any] = {
                key: stmt.excluded[key]
                for key in _values(records[0])
                if key not in ("endpoint", "identifier")
            }
            updated["updated_at"] = func.now()
            await session.execute(
                stmt.on_conflict_do_update(index_elements=["endpoint", "identifier"], set_=updated)
            )
        state = await session.get(OaiHarvestState, endpoint, with_for_update=True)
        latest = max((r.datestamp for r in records), default=None)
        if state is None:
            session.add(
                OaiHarvestState(endpoint=endpoint, last_datestamp=latest, resumption_token=token)
            )
        else:
            if latest is not None and (
                state.last_datestamp is None or latest > state.last_datestamp
            ):
                state.last_datestamp = latest
            state.resumption_token = token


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
    async with session_factory() as session:
        state = await session.get(OaiHarvestState, endpoint)
        token = state.resumption_token if state else None
        since = state.last_datestamp if state else None
    headers = {"User-Agent": user_agent(contact_email)}
    pages = upserted = deleted = 0
    while max_pages is None or pages < max_pages:
        if pages:
            await sleep(delay_s)
        params = {"verb": "ListRecords"}
        if token:
            params["resumptionToken"] = token
        else:
            params["metadataPrefix"] = "oai_dc"
            if since is not None:
                params["from"] = since.strftime("%Y-%m-%dT%H:%M:%SZ")
        page = parse_list_records(await _fetch(http, endpoint, params, headers), endpoint=endpoint)
        await _save_page(session_factory, endpoint, page.records, page.token)
        pages += 1
        deleted += sum(1 for r in page.records if r.deleted)
        upserted += len(page.records) - sum(1 for r in page.records if r.deleted)
        token = page.token
        if not token:
            break
    return HarvestStats(pages=pages, upserted=upserted, deleted=deleted)
