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
    assert (
        state.last_datestamp is not None
        and state.last_datestamp.isoformat() == "2026-11-30T14:03:16+00:00"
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
    assert dict(again.requests[0].url.params)["from"] == "2026-11-30T14:03:16Z"
    async with session_factory() as s:
        count = len((await s.execute(select(OaiRecord))).scalars().all())
    assert count == 4  # chạy lại không nhân bản dòng


async def test_harvest_sends_application_user_agent(
    session_factory: SessionFactory, clean_db: None
) -> None:
    api = _Api()
    await _harvest(session_factory, api, [], max_pages=1)
    assert api.requests[0].headers["user-agent"].startswith("CiteProof/")


_BAD_TOKEN = (
    b'<?xml version="1.0"?><OAI-PMH xmlns="http://www.openarchives.org/OAI/2.0/">'
    b"<responseDate>2026-11-30T14:00:00Z</responseDate>"
    b'<error code="badResumptionToken">expired</error></OAI-PMH>'
)


async def test_last_datestamp_advances_only_when_a_list_completes(
    session_factory: SessionFactory, clean_db: None
) -> None:
    await _harvest(session_factory, _Api(), [], max_pages=1)
    async with session_factory() as s:
        state = await s.get(OaiHarvestState, ENDPOINT)
    assert state is not None and state.last_datestamp is None  # danh sách chưa xong
    await _harvest(session_factory, _Api(), [])
    async with session_factory() as s:
        state = await s.get(OaiHarvestState, ENDPOINT)
    # Mốc lần sau = responseDate của trang đầu danh sách vừa xong (không phải datestamp lớn nhất).
    assert state is not None and state.last_datestamp is not None
    assert state.last_datestamp.isoformat() == "2026-11-30T14:03:16+00:00"


async def test_expired_token_restarts_from_last_completed_boundary(
    session_factory: SessionFactory, clean_db: None
) -> None:
    from datetime import UTC, datetime

    async with session_factory() as s:
        s.add(
            OaiHarvestState(
                endpoint=ENDPOINT,
                last_datestamp=datetime(2026, 11, 1, tzinfo=UTC),
                resumption_token="het-han",
            )
        )
        await s.commit()

    class _Expired(_Api):
        def __call__(self, request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            if dict(request.url.params).get("resumptionToken") == "het-han":
                return httpx.Response(200, content=_BAD_TOKEN)
            return (
                super().__call__(request)
                if False
                else httpx.Response(200, content=(FIXTURES / "oai_page2.xml").read_bytes())
            )

    api = _Expired()
    await _harvest(session_factory, api, [])
    params = [dict(r.url.params) for r in api.requests]
    assert params[0]["resumptionToken"] == "het-han"
    assert params[1] == {
        "verb": "ListRecords",
        "metadataPrefix": "oai_dc",
        "from": "2026-11-01T00:00:00Z",
    }


async def test_transient_errors_are_retried(
    session_factory: SessionFactory, clean_db: None
) -> None:
    class _Flaky(_Api):
        def __call__(self, request: httpx.Request) -> httpx.Response:
            if not self.requests:
                self.requests.append(request)
                return httpx.Response(503, headers={"Retry-After": "2"})
            return super().__call__(request)

    api, sleeps = _Flaky(), []
    stats = await _harvest(session_factory, api, sleeps)
    assert stats.pages == 2  # type: ignore[attr-defined]
    assert 2.0 in sleeps


async def test_illegal_xml_characters_and_duplicate_identifiers_do_not_break_a_page(
    session_factory: SessionFactory, clean_db: None
) -> None:
    body = (FIXTURES / "oai_page2.xml").read_bytes()
    body = body.replace("Đặc điểm".encode(), "Đặc\x0bđiểm".encode())
    record = body[body.index(b"<record>") : body.index(b"</record>") + len(b"</record>")]
    body = body.replace(record, record + record, 1)

    class _Dirty(_Api):
        def __call__(self, request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            return httpx.Response(200, content=body)

    stats = await _harvest(session_factory, _Dirty(), [])
    assert stats.upserted == 1  # type: ignore[attr-defined]


async def test_incremental_from_is_sent_in_utc(
    session_factory: SessionFactory, clean_db: None
) -> None:
    from datetime import datetime, timedelta, timezone

    async with session_factory() as s:
        s.add(
            OaiHarvestState(
                endpoint=ENDPOINT,
                last_datestamp=datetime(2026, 11, 30, 21, 0, tzinfo=timezone(timedelta(hours=7))),
            )
        )
        await s.commit()
    api = _Api()
    await _harvest(session_factory, api, [], max_pages=1)
    assert dict(api.requests[0].url.params)["from"] == "2026-11-30T14:00:00Z"


async def test_second_concurrent_harvest_is_skipped(
    session_factory: SessionFactory, clean_db: None
) -> None:
    from sqlalchemy import func
    from sqlalchemy import select as sa_select

    from citeproof.services.oai_harvest import lock_key

    async with session_factory() as holder:
        await holder.execute(sa_select(func.pg_advisory_lock(lock_key(ENDPOINT))))
        api = _Api()
        stats = await _harvest(session_factory, api, [])
        await holder.execute(sa_select(func.pg_advisory_unlock(lock_key(ENDPOINT))))
    assert stats.skipped is True  # type: ignore[attr-defined]
    assert api.requests == []
