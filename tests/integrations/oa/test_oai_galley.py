"""Tải PDF galley của tạp chí OJS trong nước ở S5 (chức năng #2, PR10b)."""

import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from citeproof.db.models import OaiRecord
from citeproof.integrations.oa import WorkRef
from citeproof.integrations.oa.oai_galley import OaiGalleyAccess
from citeproof.integrations.oai_pmh import oai_title_key

SessionFactory = async_sessionmaker[AsyncSession]
TITLE = "Ứng dụng mô hình Markov ẩn để nhận dạng tiếng nói trên FPGA"
pytestmark = pytest.mark.db


async def _add(session_factory: SessionFactory, galleys: list[str]) -> None:
    async with session_factory() as s:
        s.add(
            OaiRecord(
                endpoint="https://ctujsvn.ctu.edu.vn/index.php/ctujsvn/oai",
                identifier="oai:ctujsvn.ojs-3211:article/1",
                datestamp=datetime(2021, 4, 20, tzinfo=UTC),
                deleted=False,
                title=TITLE,
                title_norm=oai_title_key(TITLE),
                authors=[],
                galley_urls=galleys,
            )
        )
        await s.commit()


def _ref(title: str | None = TITLE) -> WorkRef:
    return WorkRef(
        work_id=uuid.uuid4(), doi=None, arxiv_id=None, title=title, metadata_source="oai_index"
    )


async def test_galley_view_url_becomes_download_for_allowed_host(
    session_factory: SessionFactory, clean_db: None
) -> None:
    await _add(
        session_factory, ["https://ctujsvn.ctu.edu.vn/index.php/ctujsvn/article/view/1/3818"]
    )
    [option] = await OaiGalleyAccess(session_factory, ["ctujsvn.ctu.edu.vn"]).resolve(_ref())
    assert option.url == "https://ctujsvn.ctu.edu.vn/index.php/ctujsvn/article/download/1/3818"
    assert option.provider == "oai"


async def test_disallowed_host_or_missing_title_gives_nothing(
    session_factory: SessionFactory, clean_db: None
) -> None:
    await _add(session_factory, ["https://vjol.info.vn/NNDS/article/view/91234/70001"])
    access = OaiGalleyAccess(session_factory, ["ctujsvn.ctu.edu.vn"])
    assert await access.resolve(_ref()) == []
    assert await access.resolve(_ref(None)) == []


async def test_galley_only_for_oai_index_works_with_a_unique_title(
    session_factory: SessionFactory, clean_db: None
) -> None:
    await _add(
        session_factory, ["https://ctujsvn.ctu.edu.vn/index.php/ctujsvn/article/view/1/3818"]
    )
    access = OaiGalleyAccess(session_factory, ["ctujsvn.ctu.edu.vn"])
    other = WorkRef(
        work_id=uuid.uuid4(), doi=None, arxiv_id=None, title=TITLE, metadata_source="crossref"
    )
    assert await access.resolve(other) == []
    async with session_factory() as s:
        s.add(
            OaiRecord(
                endpoint="https://ctujsvn.ctu.edu.vn/index.php/ctujsvn/oai",
                identifier="oai:ctujsvn.ojs-3211:article/99",
                datestamp=datetime(2022, 1, 1, tzinfo=UTC),
                deleted=False,
                title=TITLE,
                title_norm=oai_title_key(TITLE),
                authors=[],
                galley_urls=["https://ctujsvn.ctu.edu.vn/index.php/ctujsvn/article/view/99/1"],
            )
        )
        await s.commit()
    assert await access.resolve(_ref()) == []  # hai bài cùng tiêu đề: không đoán
