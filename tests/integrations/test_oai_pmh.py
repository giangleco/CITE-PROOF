"""Đọc phản hồi OAI-PMH `ListRecords` (oai_dc) của các tạp chí OJS (chức năng #2, PR10b)."""

from pathlib import Path

import pytest

from citeproof.core.errors import ExternalServiceError
from citeproof.integrations.oai_pmh import oai_title_key, parse_list_records

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "metadata"
CTU = "https://ctujsvn.ctu.edu.vn/index.php/ctujsvn/oai"
VJOL = "https://vjol.info.vn/index/oai"


def test_parse_ctu_page_records_and_token() -> None:
    page = parse_list_records((FIXTURES / "oai_ctu_page1.xml").read_bytes(), endpoint=CTU)
    assert page.token == "0cb33873afc101c9401109e3eb9aea5b"
    assert len(page.records) == 3
    first = page.records[0]
    assert first.identifier == "oai:ctujsvn.ojs-3211:article/1"
    assert first.deleted is False
    assert first.titles == [
        "Speech recognition using hidden Markov model on FPGA",
        "ỨNG DỤNG MÔ HÌNH MARKOV ẨN ĐỂ NHẬN DẠNG TIẾNG NÓI TRÊN FPGA",
    ]
    assert first.authors == ["Nguyễn Cao Quí"]
    assert first.year == 2013
    assert first.venue == "CTU Journal of Science"
    assert first.article_url == "https://ctujsvn.ctu.edu.vn/index.php/ctujsvn/article/view/1"
    assert first.galley_urls == ["https://ctujsvn.ctu.edu.vn/index.php/ctujsvn/article/view/1/3818"]
    assert first.language == "vie"
    assert first.datestamp.isoformat() == "2021-04-20T02:06:36+00:00"


def test_parse_vjol_rewrites_index_urls_and_reads_doi_and_deleted() -> None:
    page = parse_list_records((FIXTURES / "oai_page2.xml").read_bytes(), endpoint=VJOL)
    assert page.token is None  # token rỗng: hết danh sách
    live, deleted = page.records
    assert live.article_url == "https://vjol.info.vn/NNDS/article/view/91234"
    assert live.galley_urls == ["https://vjol.info.vn/NNDS/article/view/91234/70001"]
    assert live.doi == "10.68350/nnds.2024.12"
    assert (live.authors, live.year, live.venue) == (
        ["Trần, Thị Lan"],
        2024,
        "Ngôn ngữ và Đời sống",
    )
    assert deleted.deleted is True and deleted.titles == []


def test_no_records_match_is_an_empty_page() -> None:
    body = (
        b'<?xml version="1.0"?><OAI-PMH xmlns="http://www.openarchives.org/OAI/2.0/">'
        b'<error code="noRecordsMatch">No records</error></OAI-PMH>'
    )
    page = parse_list_records(body, endpoint=CTU)
    assert page.records == [] and page.token is None


@pytest.mark.parametrize(
    "body",
    [
        b'<?xml version="1.0"?><OAI-PMH xmlns="http://www.openarchives.org/OAI/2.0/">'
        b'<error code="badResumptionToken">x</error></OAI-PMH>',
        b"not xml",
        b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "a">]><OAI-PMH>&a;</OAI-PMH>',
    ],
)
def test_protocol_errors_and_bad_xml_raise(body: bytes) -> None:
    with pytest.raises(ExternalServiceError):
        parse_list_records(body, endpoint=CTU)


def test_title_key_folds_accents_case_and_punctuation() -> None:
    assert oai_title_key("ỨNG DỤNG mô hình Markov ẩn: nhận dạng!") == (
        "ung dung mo hinh markov an nhan dang"
    )
    assert oai_title_key("Đặc điểm") == oai_title_key("dac diem")
