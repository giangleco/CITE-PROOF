"""Thu thập OAI-PMH vào chỉ mục cục bộ (chức năng #2, PR10b)."""

from pathlib import Path

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from citeproof.db.models import OaiHarvestState, OaiRecord
from citeproof.services.oai_harvest import harvest

SessionFactory = async_sessionmaker[AsyncSession]
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "metadata"
ENDPOINT = "https://ctujsvn.ctu.edu.vn/index.php/ctujsvn/oai"
pytestmark = pytest.mark.db


class _Api:
    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        params = dict(request.url.params)
        name = "oai_page2.xml" if "resumptionToken" in params else "oai_ctu_page1.xml"
        return httpx.Response(200, content=(FIXTURES / name).read_bytes())


async def _harvest(
    session_factory: SessionFactory, api: _Api, sleeps: list[float], **kwargs: object
) -> object:
    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)

    async with httpx.AsyncClient(transport=httpx.MockTransport(api)) as http:
        return await harvest(
            session_factory,
            http,
            ENDPOINT,
            delay_s=5.0,
            sleep=sleep,
            **kwargs,  # type: ignore[arg-type]
        )


async def test_harvest_follows_resumption_and_upserts(
    session_factory: SessionFactory, clean_db: None
) -> None:
    api, sleeps = _Api(), []
    stats = await _harvest(session_factory, api, sleeps)
    assert [dict(r.url.params) for r in api.requests] == [
        {"verb": "ListRecords", "metadataPrefix": "oai_dc"},
        {"verb": "ListRecords", "resumptionToken": "0cb33873afc101c9401109e3eb9aea5b"},
    ]
    assert sleeps == [5.0]
    assert stats.pages == 2 and stats.upserted == 4 and stats.deleted == 1  # type: ignore[attr-defined]
    async with session_factory() as s:
        rows = {r.identifier: r for r in (await s.execute(select(OaiRecord))).scalars()}
        state = await s.get(OaiHarvestState, ENDPOINT)
    assert rows["oai:ctujsvn.ojs-3211:article/1"].title_norm.startswith("speech recognition")
    assert rows["oai:ctujsvn.ojs-3211:article/1"].alt_title_norm.startswith("ung dung mo hinh")
    assert rows["oai:ctujsvn.ojs-3211:article/2"].deleted is True
    assert state is not None and state.resumption_token is None
    assert state.last_datestamp is not None and state.last_datestamp.isoformat().startswith(
        "2026-11-29"
    )


async def test_harvest_resumes_from_saved_token(
    session_factory: SessionFactory, clean_db: None
) -> None:
    first, sleeps = _Api(), []
    await _harvest(session_factory, first, sleeps, max_pages=1)
    async with session_factory() as s:
        state = await s.get(OaiHarvestState, ENDPOINT)
    assert state is not None and state.resumption_token == "0cb33873afc101c9401109e3eb9aea5b"
    second = _Api()
    await _harvest(session_factory, second, sleeps)
    assert "resumptionToken" in dict(second.requests[0].url.params)


async def test_harvest_incremental_from_last_datestamp(
    session_factory: SessionFactory, clean_db: None
) -> None:
    await _harvest(session_factory, _Api(), [])
    again = _Api()
    await _harvest(session_factory, again, [])
    assert dict(again.requests[0].url.params)["from"] == "2026-11-29T00:00:00Z"
    async with session_factory() as s:
        count = len((await s.execute(select(OaiRecord))).scalars().all())
    assert count == 4  # chạy lại không nhân bản dòng


async def test_harvest_sends_application_user_agent(
    session_factory: SessionFactory, clean_db: None
) -> None:
    api = _Api()
    await _harvest(session_factory, api, [], max_pages=1)
    assert api.requests[0].headers["user-agent"].startswith("CiteProof/")
