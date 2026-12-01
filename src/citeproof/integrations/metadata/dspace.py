"""Connector kho DSpace của các trường trong nước (chức năng #2, PR10a).

- `DSpaceRestConnector`: DSpace 7 REST `/discover/search/objects` (ví dụ ĐHQGHN,
  `https://repository.vnu.edu.vn/server/api`). Tìm theo tiêu đề, lọc năm ±1 bằng
  `f.dateIssued`; không lọc tác giả bằng `equals` (định dạng tên trong bài hiếm khi khớp
  từng ký tự với kho) mà để `matcher.pick_best` so họ tác giả.
- `DSpaceOpenSearchConnector`: OpenSearch Atom `/open-search/?query=&format=atom` của
  DSpace 6 / DSpace-CRIS (ví dụ UEH). XML đọc bằng `defusedxml` (chặn entity).

Cả hai chỉ trả metadata (luận văn thường ẩn PDF với người dùng ẩn danh), không có DOI;
`get_by_doi` luôn None. Tên nguồn là `dspace:<host>` / `opensearch:<host>`. Tên tác giả
dạng "Họ, Tên" hoặc theo thứ tự tiếng Việt "Họ Đệm Tên".
"""

import re
from typing import Any
from urllib.parse import urlsplit
from xml.etree.ElementTree import Element

from defusedxml import ElementTree as SafeET
from defusedxml.common import DefusedXmlException

from citeproof.core.domain import ParsedReference
from citeproof.core.settings import Settings
from citeproof.integrations.metadata.base import (
    DEFAULT_TIMEOUT_S,
    as_dict,
    as_list,
    as_str,
    bad_envelope,
    get_bytes,
    get_json,
    parse_records,
    search_fields,
    title_query,
    user_agent,
    year_window,
)
from citeproof.integrations.metadata.models import WorkAuthor, WorkRecord

_ATOM = "{http://www.w3.org/2005/Atom}"


def source_name_for(kind: str, base_url: str) -> str:
    """`dspace:<host>` hoặc `opensearch:<host>` cho base URL đã cấu hình."""
    host = (urlsplit(base_url).hostname or base_url).lower()
    return f"{kind}:{host}"


def vn_source_names(settings: Settings) -> list[str]:
    """Tên các nguồn trong nước đang bật, theo thứ tự tra (REST, OpenSearch, CORE)."""
    if not settings.vn_sources_enabled:
        return []
    names = [source_name_for("dspace", url) for url in settings.dspace_rest_urls]
    names += [source_name_for("opensearch", url) for url in settings.dspace_opensearch_urls]
    if settings.core_api_key is not None and settings.core_api_key.get_secret_value().strip():
        names.append("core")
    return list(dict.fromkeys(names))


def vn_author(name: Any) -> WorkAuthor | None:
    """ "Họ, Tên" → (Họ, Tên); không có dấu phẩy → từ đầu là họ (thứ tự tên tiếng Việt)."""
    text = as_str(name)
    if text is None:
        return None
    if "," in text:
        family, _, given = text.partition(",")
        if family.strip():
            return WorkAuthor(family=family.strip(), given=given.strip() or None)
    tokens = text.split(" ")
    return WorkAuthor(family=tokens[0], given=" ".join(tokens[1:]) or None)


# Ký tự đặc biệt của cú pháp truy vấn Solr: gửi nguyên văn có thể làm kho trả lỗi 400/500.
_SOLR_SPECIAL = re.compile(r'[+\-&|!(){}\[\]^"~*?:\\/]')


def solr_safe(query: str) -> str:
    return " ".join(_SOLR_SPECIAL.sub(" ", query).split())


def _year(value: str | None) -> int | None:
    if not value or len(value) < 4 or not value[:4].isdigit():
        return None
    year = int(value[:4])
    return year if 1000 <= year <= 2999 else None


class DSpaceRestConnector:
    def __init__(
        self,
        http: Any,
        base_url: str,
        *,
        contact_email: str | None = None,
        timeout_s: float = DEFAULT_TIMEOUT_S,
    ) -> None:
        self._http = http
        self._url = base_url.rstrip("/") + "/discover/search/objects"
        self.name = source_name_for("dspace", base_url)
        self._headers = {"User-Agent": user_agent(contact_email), "Accept": "application/json"}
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
        query = solr_safe(query)
        if not query:
            return []
        params = {"query": query, "dsoType": "ITEM", "size": str(limit)}
        if year is not None:
            low, high = year_window(year)
            params["f.dateIssued"] = f"[{low} TO {high}],equals"
        data = await get_json(
            self._http,
            self._url,
            source=self.name,
            timeout_s=self._timeout_s,
            params=params,
            headers=self._headers,
        )
        if data is None:
            return []
        result = as_dict(as_dict(as_dict(data).get("_embedded")).get("searchResult"))
        if not result:
            raise bad_envelope(self.name)
        objects = as_list(as_dict(result.get("_embedded")).get("objects"))
        items = [as_dict(as_dict(o).get("_embedded")).get("indexableObject") for o in objects]
        return parse_records(items, self._parse, source=self.name)

    def _parse(self, item: dict[str, Any]) -> WorkRecord | None:
        metadata = as_dict(item.get("metadata"))

        def values(key: str) -> list[str]:
            out: list[str] = []
            for entry in as_list(metadata.get(key)):
                text = as_str(as_dict(entry).get("value"))
                if text:
                    out.append(text)
            return out

        titles = values("dc.title")
        handle = as_str(item.get("handle")) or as_str(item.get("uuid"))
        if not titles or not handle:
            return None
        authors = [a for a in (vn_author(n) for n in values("dc.contributor.author")) if a]
        issued = values("dc.date.issued")
        kinds = values("dc.type")
        languages = values("dc.language.iso")
        abstracts = values("dc.description.abstract")
        return WorkRecord(
            source=self.name,
            source_id=handle,
            title=titles[0],
            authors=authors,
            year=_year(issued[0]) if issued else None,
            abstract=abstracts[0] if abstracts else None,
            language=languages[0] if languages else None,
            work_type=kinds[0] if kinds else None,
        )


class DSpaceOpenSearchConnector:
    def __init__(
        self,
        http: Any,
        base_url: str,
        *,
        contact_email: str | None = None,
        timeout_s: float = DEFAULT_TIMEOUT_S,
    ) -> None:
        self._http = http
        self._url = base_url
        self.name = source_name_for("opensearch", base_url)
        self._headers = {"User-Agent": user_agent(contact_email)}
        self._timeout_s = timeout_s

    async def get_by_doi(self, doi: str) -> WorkRecord | None:
        return None

    async def search(self, ref: ParsedReference, limit: int = 5) -> list[WorkRecord]:
        return await self._search(title_query(search_fields(ref)), limit=limit)

    async def search_text(
        self, query: str, *, year: int | None = None, limit: int = 5
    ) -> list[WorkRecord]:
        return await self._search(query, limit=limit)

    async def _search(self, query: str, *, limit: int) -> list[WorkRecord]:
        query = solr_safe(query)
        if not query:
            return []
        body = await get_bytes(
            self._http,
            self._url,
            source=self.name,
            timeout_s=self._timeout_s,
            params={"query": query, "format": "atom", "rpp": str(limit)},
            headers=self._headers,
        )
        if body is None:
            return []
        try:
            root = SafeET.fromstring(body)
        except (SafeET.ParseError, DefusedXmlException, ValueError) as exc:
            raise bad_envelope(self.name) from exc
        if root.tag != f"{_ATOM}feed":
            raise bad_envelope(self.name)
        entries = [self._entry(e) for e in root.findall(f"{_ATOM}entry")]
        return parse_records(entries, self._parse, source=self.name)

    @staticmethod
    def _entry(entry: Element) -> dict[str, Any]:
        def text(tag: str) -> str | None:
            node = entry.find(f"{_ATOM}{tag}")
            return node.text if node is not None else None

        link = entry.find(f"{_ATOM}link")
        return {
            "title": text("title"),
            "id": text("id") or (link.get("href") if link is not None else None),
            "published": text("published"),
            "authors": [
                node.text for node in entry.findall(f"{_ATOM}author/{_ATOM}name") if node.text
            ],
        }

    def _parse(self, item: dict[str, Any]) -> WorkRecord | None:
        title = as_str(item.get("title"))
        source_id = as_str(item.get("id"))
        if not title or not source_id:
            return None
        return WorkRecord(
            source=self.name,
            source_id=source_id,
            title=title,
            authors=[a for a in (vn_author(n) for n in as_list(item.get("authors"))) if a],
            year=_year(as_str(item.get("published"))),
        )
