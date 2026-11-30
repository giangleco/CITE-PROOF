"""Connector kho luận văn và tạp chí trong nước (chức năng #2, PR10a).

Fixture DSpace REST (VNU) và OpenSearch (UEH) là phản hồi thật đã ghi ngày 30/11/2026 (rút gọn
trường không dùng); phản hồi CORE dựng theo tài liệu API v3 (chưa gọi được máy chủ thật).
"""

from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from citeproof.core.domain import ParsedReference
from citeproof.core.errors import ExternalServiceError, RetryableError
from citeproof.integrations.metadata.core_api import CoreConnector
from citeproof.integrations.metadata.dspace import (
    DSpaceOpenSearchConnector,
    DSpaceRestConnector,
    source_name_for,
)
from tests.integrations.metadata.fakes import FakeApi, json_response, load_fixture

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "metadata"
VNU = "https://repository.vnu.edu.vn/server/api"
UEH = "https://digital.lib.ueh.edu.vn/open-search/"
REF = ParsedReference(
    title="Nghiên cứu tích hợp đảm bảo tính công bằng cho các mô hình học máy áp dụng AutoML",
    authors=["Kiều Thị Nhung"],
    year=2025,
)


def _query(request: httpx.Request) -> dict[str, list[str]]:
    return parse_qs(urlsplit(str(request.url)).query)


def test_source_names_use_host() -> None:
    assert source_name_for("dspace", VNU) == "dspace:repository.vnu.edu.vn"
    assert source_name_for("opensearch", UEH) == "opensearch:digital.lib.ueh.edu.vn"


async def test_dspace_rest_builds_title_and_year_query() -> None:
    api = FakeApi(lambda request: json_response(load_fixture("dspace_vnu_search")))
    connector = DSpaceRestConnector(api.client(), VNU)
    await connector.search(REF, limit=3)
    [request] = api.requests
    assert str(request.url).startswith(f"{VNU}/discover/search/objects?")
    params = _query(request)
    assert params["query"] == [REF.title]
    assert params["dsoType"] == ["ITEM"]
    assert params["size"] == ["3"]
    assert params["f.dateIssued"] == ["[2024 TO 2026],equals"]
    assert "f.author" not in params
    assert request.headers["user-agent"].startswith("CiteProof/")


async def test_dspace_rest_parses_items() -> None:
    api = FakeApi(lambda request: json_response(load_fixture("dspace_vnu_search")))
    records = await DSpaceRestConnector(api.client(), VNU).search(REF)
    first = records[0]
    assert first.source == "dspace:repository.vnu.edu.vn"
    assert first.source_id == "VNU_123/173395"
    assert first.title.startswith("Nghiên cứu tích hợp đảm bảo tính công bằng")
    assert (first.authors[0].family, first.authors[0].given) == ("Kiều", "Thị Nhung")
    assert first.year == 2025
    assert first.work_type == "Thesis"
    assert first.language == "vi"
    assert first.abstract and first.abstract.startswith("Sự phát triển mạnh mẽ")
    assert first.doi is None
    assert len(records) == 2


async def test_dspace_rest_search_text_and_no_doi_lookup() -> None:
    api = FakeApi(lambda request: json_response(load_fixture("dspace_vnu_search")))
    connector = DSpaceRestConnector(api.client(), VNU)
    assert await connector.get_by_doi("10.1/x") is None
    assert api.calls == 0
    records = await connector.search_text("học máy công bằng", year=None, limit=2)
    assert records and "f.dateIssued" not in _query(api.requests[0])


async def test_dspace_opensearch_parses_atom() -> None:
    body = (FIXTURES / "opensearch_ueh_search.xml").read_bytes()
    api = FakeApi(lambda request: httpx.Response(200, content=body))
    connector = DSpaceOpenSearchConnector(api.client(), UEH)
    records = await connector.search(ParsedReference(title="tài chính", year=2013), limit=2)
    params = _query(api.requests[0])
    assert params["query"] == ["tài chính"] and params["format"] == ["atom"]
    assert params["rpp"] == ["2"]
    first = records[0]
    assert first.source == "opensearch:digital.lib.ueh.edu.vn"
    assert first.source_id == "https://digital.lib.ueh.edu.vn/handle/UEH/52034"
    assert first.title.startswith("Vai trò của các tỷ số tài chính")
    assert (first.authors[0].family, first.authors[0].given) == ("Hoàng", "Thị Minh Thư")
    assert first.year == 2013


async def test_opensearch_rejects_xml_entities() -> None:
    evil = (
        b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]>'
        b'<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>&a;</title></entry></feed>'
    )
    api = FakeApi(lambda request: httpx.Response(200, content=evil))
    with pytest.raises(ExternalServiceError):
        await DSpaceOpenSearchConnector(api.client(), UEH).search(REF)


CORE_RESPONSE = {
    "totalHits": 1,
    "limit": 5,
    "offset": 0,
    "results": [
        {
            "id": 123456789,
            "title": "Ứng dụng học máy trong dự báo phụ tải điện",
            "authors": [{"name": "Nguyễn, Văn An"}, {"name": "Trần Thị Bình"}],
            "yearPublished": 2021,
            "doi": None,
            "abstract": "Bài báo trình bày ...",
            "downloadUrl": "https://core.ac.uk/download/123456789.pdf",
            "language": {"code": "vi", "name": "Vietnamese"},
        },
        {"id": 2, "title": None},
    ],
}


async def test_core_requires_key_and_sends_bearer() -> None:
    api = FakeApi(lambda request: json_response(CORE_RESPONSE))
    connector = CoreConnector(api.client(), api_key="core-key")
    await connector.search(ParsedReference(title='Học máy "dự báo"', year=2021), limit=5)
    [request] = api.requests
    assert str(request.url).startswith("https://api.core.ac.uk/v3/search/works?")
    assert request.headers["authorization"] == "Bearer core-key"
    params = _query(request)
    assert params["q"] == ['title:"Học máy dự báo" AND yearPublished>=2020 AND yearPublished<=2022']
    assert params["limit"] == ["5"]


async def test_core_parses_results_and_skips_untitled() -> None:
    api = FakeApi(lambda request: json_response(CORE_RESPONSE))
    [record] = await CoreConnector(api.client(), api_key="k").search(REF)
    assert record.source == "core" and record.source_id == "123456789"
    assert record.title == "Ứng dụng học máy trong dự báo phụ tải điện"
    assert [(a.family, a.given) for a in record.authors] == [
        ("Nguyễn", "Văn An"),
        ("Bình", "Trần Thị"),
    ]
    assert record.year == 2021 and record.language == "vi"


@pytest.mark.parametrize(
    ("status", "error"),
    [(429, RetryableError), (503, RetryableError), (403, ExternalServiceError)],
)
async def test_errors_map_like_other_connectors(status: int, error: type[Exception]) -> None:
    for make in (
        lambda c: DSpaceRestConnector(c, VNU),
        lambda c: DSpaceOpenSearchConnector(c, UEH),
        lambda c: CoreConnector(c, api_key="k"),
    ):
        api = FakeApi(lambda request: httpx.Response(status, text="lỗi bí mật"))
        with pytest.raises(error) as exc:
            await make(api.client()).search(REF)
        assert REF.title not in str(exc.value) and "bí mật" not in str(exc.value)


async def test_dspace_bad_envelope_is_error() -> None:
    api = FakeApi(lambda request: json_response({"unexpected": True}))
    with pytest.raises(ExternalServiceError):
        await DSpaceRestConnector(api.client(), VNU).search(REF)


async def test_dspace_404_is_not_found() -> None:
    api = FakeApi(lambda request: httpx.Response(404))
    assert await DSpaceRestConnector(api.client(), VNU).search(REF) == []


async def test_dspace_query_strips_solr_metacharacters() -> None:
    api = FakeApi(lambda request: json_response(load_fixture("dspace_vnu_search")))
    ref = ParsedReference(title='Học máy: "mô hình" (AutoML) - so sánh [2024]? A/B', year=None)
    await DSpaceRestConnector(api.client(), VNU).search(ref)
    assert _query(api.requests[0])["query"] == ["Học máy mô hình AutoML so sánh 2024 A B"]


async def test_core_authors_use_family_last_without_comma() -> None:
    payload = {"results": [{"id": 1, "title": "X", "authors": [{"name": "John Smith"}]}]}
    api = FakeApi(lambda request: json_response(payload))
    [record] = await CoreConnector(api.client(), api_key="k").search(REF)
    assert (record.authors[0].family, record.authors[0].given) == ("Smith", "John")
