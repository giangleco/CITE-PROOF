"""Connector CORE API v3 (core.ac.uk), bộ tổng hợp kho truy cập mở (chức năng #2, PR10a).

Chỉ bật khi có `CITEPROOF_CORE_API_KEY` (Bearer). Tìm theo `title:"…"` và năm ±1 bằng
`yearPublished`. Hạn mức miễn phí khoảng 5 request / 10 s; gateway giới hạn ở 0,5 req/s.
Phản hồi dựng theo tài liệu API v3; chưa gọi thử được máy chủ thật (30/11/2026).
"""

from typing import Any

from citeproof.core.domain import ParsedReference, normalize_doi
from citeproof.integrations.metadata.base import (
    DEFAULT_TIMEOUT_S,
    as_dict,
    as_list,
    as_str,
    as_year,
    bad_envelope,
    get_json,
    parse_records,
    search_fields,
    title_query,
    user_agent,
    year_window,
)
from citeproof.integrations.metadata.dspace import vn_author
from citeproof.integrations.metadata.models import WorkRecord

CORE_SEARCH_URL = "https://api.core.ac.uk/v3/search/works"
NAME = "core"


class CoreConnector:
    name = NAME

    def __init__(
        self,
        http: Any,
        *,
        api_key: str,
        contact_email: str | None = None,
        timeout_s: float = DEFAULT_TIMEOUT_S,
    ) -> None:
        self._http = http
        self._headers = {
            "User-Agent": user_agent(contact_email),
            "Authorization": f"Bearer {api_key}",
        }
        self._timeout_s = timeout_s

    async def get_by_doi(self, doi: str) -> WorkRecord | None:
        return None

    async def search(self, ref: ParsedReference, limit: int = 5) -> list[WorkRecord]:
        return await self._search(title_query(search_fields(ref)), year=ref.year, limit=limit)

    async def search_text(
        self, query: str, *, year: int | None = None, limit: int = 5
    ) -> list[WorkRecord]:
        return await self._search(query, year=year, limit=limit)

    async def _search(self, query: str, *, year: int | None, limit: int) -> list[WorkRecord]:
        title = query.replace('"', "").strip()
        if not title:
            return []
        q = f'title:"{title}"'
        if year is not None:
            low, high = year_window(year)
            q += f" AND yearPublished>={low} AND yearPublished<={high}"
        data = await get_json(
            self._http,
            CORE_SEARCH_URL,
            source=NAME,
            timeout_s=self._timeout_s,
            params={"q": q, "limit": str(limit)},
            headers=self._headers,
        )
        if data is None:
            return []
        if not isinstance(data, dict) or "results" not in data:
            raise bad_envelope(NAME)
        return parse_records(as_list(data.get("results")), _parse, source=NAME)


def _parse(item: dict[str, Any]) -> WorkRecord | None:
    title = as_str(item.get("title"))
    identifier = item.get("id")
    if not title or identifier is None:
        return None
    authors = [
        a for a in (vn_author(as_dict(x).get("name")) for x in as_list(item.get("authors"))) if a
    ]
    language = as_str(as_dict(item.get("language")).get("code"))
    return WorkRecord(
        source=NAME,
        source_id=str(identifier),
        title=title,
        authors=authors,
        year=as_year(item.get("yearPublished")),
        doi=normalize_doi(as_str(item.get("doi"))),
        abstract=as_str(item.get("abstract")),
        language=language,
    )
