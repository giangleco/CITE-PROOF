"""Tra tài liệu trong chỉ mục OAI-PMH cục bộ bằng trigram (chức năng #2, PR10b)."""

from datetime import UTC, datetime

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from citeproof.core.domain import ParsedReference
from citeproof.core.settings import Settings
from citeproof.db.models import OaiRecord
from citeproof.integrations.metadata import make_gateway_factory
from citeproof.integrations.metadata.oai_index import OaiIndexConnector
from citeproof.integrations.oai_pmh import oai_title_key

SessionFactory = async_sessionmaker[AsyncSession]
TITLE = "Đặc điểm ngữ âm của phương ngữ Nam Bộ trong giao tiếp hằng ngày"


async def _add(
    session_factory: SessionFactory, identifier: str, title: str, **extra: object
) -> None:
    values: dict[str, object] = {
        "endpoint": "https://vjol.info.vn/index/oai",
        "identifier": identifier,
        "datestamp": datetime(2026, 11, 1, tzinfo=UTC),
        "deleted": False,
        "title": title,
        "title_norm": oai_title_key(title),
        "authors": ["Trần, Thị Lan"],
        "year": 2024,
        "venue": "Ngôn ngữ và Đời sống",
        "language": "vie",
        "galley_urls": [],
        **extra,
    }
    async with session_factory() as s:
        s.add(OaiRecord(**values))
        await s.commit()


@pytest.mark.db
async def test_oai_index_matches_typos_and_missing_accents(
    session_factory: SessionFactory, clean_db: None
) -> None:
    await _add(session_factory, "oai:a/1", TITLE)
    await _add(session_factory, "oai:a/2", "Kinh tế học vĩ mô và chính sách tiền tệ")
    connector = OaiIndexConnector(session_factory)
    typo = ParsedReference(title="Đặc điểm ngữ âm của phương ngũ Nam Bộ trong giao tiếp", year=2024)
    [record] = await connector.search(typo)
    assert record.source == "oai_index" and record.source_id == "oai:a/1"
    assert record.title == TITLE and record.year == 2024 and record.language == "vi"
    assert (record.authors[0].family, record.authors[0].given) == ("Trần", "Thị Lan")
    plain = await connector.search(ParsedReference(title="dac diem ngu am cua phuong ngu nam bo"))
    assert [r.source_id for r in plain] == ["oai:a/1"]
    assert await connector.search(ParsedReference(title="Deep residual learning")) == []


@pytest.mark.db
async def test_oai_index_filters_year_deleted_and_uses_alternate_title(
    session_factory: SessionFactory, clean_db: None
) -> None:
    await _add(session_factory, "oai:a/1", TITLE, year=2015)
    await _add(session_factory, "oai:a/2", TITLE, deleted=True)
    await _add(
        session_factory,
        "oai:a/3",
        "Speech recognition using hidden Markov model on FPGA",
        alt_title="Ứng dụng mô hình Markov ẩn để nhận dạng tiếng nói trên FPGA",
        alt_title_norm=oai_title_key("Ứng dụng mô hình Markov ẩn để nhận dạng tiếng nói trên FPGA"),
        year=2013,
    )
    connector = OaiIndexConnector(session_factory)
    assert await connector.search(ParsedReference(title=TITLE, year=2024)) == []
    [alt] = await connector.search(
        ParsedReference(title="Ứng dụng mô hình Markov ẩn để nhận dạng tiếng nói trên FPGA")
    )
    assert alt.source_id == "oai:a/3"
    assert alt.title == "Ứng dụng mô hình Markov ẩn để nhận dạng tiếng nói trên FPGA"
    assert await connector.get_by_doi("10.1/x") is None


async def test_gateway_puts_local_index_first_among_domestic_sources() -> None:
    settings = Settings(_env_file=None)
    async with httpx.AsyncClient() as http:
        gateway = make_gateway_factory(settings, http, async_sessionmaker())()
    assert gateway.sources == (
        "crossref",
        "openalex",
        "semantic_scholar",
        "oai_index",
        "dspace:repository.vnu.edu.vn",
    )
    no_oai = Settings(_env_file=None, oai_endpoints=[])
    async with httpx.AsyncClient() as http:
        gateway = make_gateway_factory(no_oai, http, async_sessionmaker())()
    assert "oai_index" not in gateway.sources
