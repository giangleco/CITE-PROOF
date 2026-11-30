"""Đọc phản hồi OAI-PMH `ListRecords` (`oai_dc`) của tạp chí OJS (chức năng #2, PR10b).

OAI-PMH không tìm kiếm được, chỉ thu thập theo `from=` và `resumptionToken`; bản ghi được lưu
vào chỉ mục cục bộ (`oai_records`) rồi tra bằng trigram. XML đọc bằng `defusedxml`. Lỗi giao
thức (trừ `noRecordsMatch`, tức trang rỗng) và XML hỏng thành `ExternalServiceError`; thông báo
không chứa nội dung phản hồi.
"""

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import UTC, datetime
from xml.etree.ElementTree import Element

from defusedxml import ElementTree as SafeET
from defusedxml.common import DefusedXmlException

from citeproof.core.domain import normalize_doi
from citeproof.core.errors import ExternalServiceError

__all__ = [
    "OaiBadResumptionTokenError",
    "OaiPage",
    "OaiRecordData",
    "oai_title_key",
    "parse_list_records",
]

_OAI = "{http://www.openarchives.org/OAI/2.0/}"
_DC = "{http://purl.org/dc/elements/1.1/}"
_NON_WORD = re.compile(r"[\W_]+")
_DOI = re.compile(r"^10\.\d{4,9}/\S+$")
_YEAR = re.compile(r"(\d{4})")
_INDEX_PATH = "/index/article/"
# Ký tự điều khiển không hợp lệ trong XML 1.0: một ký tự lạc trong tiêu đề sẽ làm hỏng cả trang.
_ILLEGAL_XML = re.compile(rb"[\x00-\x08\x0b\x0c\x0e-\x1f]")


class OaiBadResumptionTokenError(ExternalServiceError):
    """Token phân trang hết hạn hoặc không hợp lệ: phải bắt đầu lại danh sách."""


def oai_title_key(text: str) -> str:
    """Khóa so khớp tiêu đề: bỏ dấu tiếng Việt, chữ thường, dấu câu thành khoảng trắng."""
    decomposed = unicodedata.normalize("NFD", text)
    plain = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    plain = plain.replace("đ", "d").replace("Đ", "D").lower()
    return _NON_WORD.sub(" ", plain).strip()


@dataclass(frozen=True)
class OaiRecordData:
    endpoint: str
    identifier: str
    datestamp: datetime
    deleted: bool = False
    titles: list[str] = field(default_factory=list)
    authors: list[str] = field(default_factory=list)
    year: int | None = None
    venue: str | None = None
    doi: str | None = None
    article_url: str | None = None
    galley_urls: list[str] = field(default_factory=list)
    language: str | None = None


@dataclass(frozen=True)
class OaiPage:
    records: list[OaiRecordData]
    token: str | None
    # `responseDate` của máy chủ: mốc `from` an toàn cho lần thu thập tăng dần kế tiếp.
    response_date: datetime | None = None


def _bad(endpoint: str) -> ExternalServiceError:
    return ExternalServiceError(
        "Nguồn OAI-PMH trả phản hồi không đọc được.", code="OAI_BAD_RESPONSE"
    )


def _text(node: Element | None) -> str | None:
    if node is None or node.text is None:
        return None
    value = " ".join(unicodedata.normalize("NFC", node.text).split())
    return value or None


def _datestamp(value: str | None) -> datetime:
    if not value:
        return datetime(1970, 1, 1, tzinfo=UTC)
    text = value.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return datetime(1970, 1, 1, tzinfo=UTC)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _rewrite(url: str, journal: str | None) -> str:
    """VJOL: `/index/article/view/ID` chuyển hướng tới trang đăng nhập; dùng đường dẫn tạp chí."""
    if journal and _INDEX_PATH in url:
        return url.replace(_INDEX_PATH, f"/{journal}/article/", 1)
    return url


def _record(node: Element, endpoint: str) -> OaiRecordData | None:
    header = node.find(f"{_OAI}header")
    if header is None:
        return None
    identifier = _text(header.find(f"{_OAI}identifier"))
    if identifier is None:
        return None
    datestamp = _datestamp(_text(header.find(f"{_OAI}datestamp")))
    if header.get("status") == "deleted":
        return OaiRecordData(endpoint, identifier, datestamp, deleted=True)
    specs = [s for s in (_text(n) for n in header.findall(f"{_OAI}setSpec")) if s]
    journal = specs[0].split(":", 1)[0] if specs and ":" in specs[0] else None
    dc = node.find(f"{_OAI}metadata")
    if dc is None:
        return None

    def values(tag: str) -> list[str]:
        return [v for v in (_text(n) for n in dc.iter(f"{_DC}{tag}")) if v]

    identifiers = values("identifier")
    urls = [u for u in identifiers if u.startswith(("http://", "https://"))]
    dois = [normalize_doi(i) for i in identifiers if _DOI.match(i.strip())]
    dates = values("date")
    year_match = _YEAR.search(dates[0]) if dates else None
    sources = values("source")
    languages = values("language")
    return OaiRecordData(
        endpoint=endpoint,
        identifier=identifier,
        datestamp=datestamp,
        titles=values("title"),
        authors=values("creator"),
        year=int(year_match.group(1)) if year_match else None,
        venue=sources[0].split(";", 1)[0].strip() if sources else None,
        doi=next((d for d in dois if d), None),
        article_url=_rewrite(urls[0], journal) if urls else None,
        galley_urls=[
            _rewrite(u, journal)
            for u in values("relation")
            if u.startswith(("http://", "https://"))
        ],
        language=languages[0] if languages else None,
    )


def parse_list_records(body: bytes, *, endpoint: str) -> OaiPage:
    """Bản ghi và `resumptionToken` (None khi rỗng: hết danh sách) của một trang."""
    try:
        root = SafeET.fromstring(_ILLEGAL_XML.sub(b"", body))
    except (SafeET.ParseError, DefusedXmlException, ValueError) as exc:
        raise _bad(endpoint) from exc
    if root.tag != f"{_OAI}OAI-PMH":
        raise _bad(endpoint)
    response_date = _text(root.find(f"{_OAI}responseDate"))
    responded = _datestamp(response_date) if response_date else None
    error = root.find(f"{_OAI}error")
    if error is not None:
        if error.get("code") == "noRecordsMatch":
            return OaiPage([], None, responded)
        if error.get("code") == "badResumptionToken":
            raise OaiBadResumptionTokenError(
                "Token phân trang OAI-PMH hết hạn.", code="OAI_BAD_RESUMPTION_TOKEN"
            )
        raise ExternalServiceError(
            f"Nguồn OAI-PMH báo lỗi {error.get('code') or 'unknown'}.", code="OAI_ERROR"
        )
    listing = root.find(f"{_OAI}ListRecords")
    if listing is None:
        raise _bad(endpoint)
    parsed = [r for r in (_record(n, endpoint) for n in listing.findall(f"{_OAI}record")) if r]
    # Một identifier chỉ một lần mỗi trang (bản sau thắng): upsert không nhận khóa trùng.
    records = list({r.identifier: r for r in parsed}.values())
    token = _text(listing.find(f"{_OAI}resumptionToken"))
    return OaiPage(records, token, responded)
