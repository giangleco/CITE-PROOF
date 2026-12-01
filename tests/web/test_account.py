import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from citeproof.db.models import Document, LoginAttempt, User
from tests.web.conftest import PASSWORD, login, page_csrf
from tests.web.report_helpers import sample_run

SessionFactory = async_sessionmaker[AsyncSession]


@pytest.mark.db
async def test_delete_document_confirm_and_post(
    client: httpx.AsyncClient, session_factory: SessionFactory
) -> None:
    run_id = await sample_run(client, session_factory)
    async with session_factory() as s:
        doc_id = (await s.execute(select(Document.id))).scalar_one()
    confirm = await client.get(f"/documents/{doc_id}/delete")
    assert confirm.status_code == 200 and "Xóa vĩnh viễn" in confirm.text
    token = await page_csrf(client, f"/runs/{run_id}/report")
    response = await client.post(f"/documents/{doc_id}/delete", data={"csrf_token": token})
    assert response.status_code == 303 and response.headers["location"] == "/documents?done=deleted"
    listing = (await client.get(response.headers["location"])).text
    assert 'data-toast="Đã xóa bài"' in listing
    async with session_factory() as s:
        assert await s.scalar(select(func.count()).select_from(Document)) == 0


@pytest.mark.db
async def test_delete_document_requires_csrf(
    client: httpx.AsyncClient, session_factory: SessionFactory
) -> None:
    await sample_run(client, session_factory)
    async with session_factory() as s:
        doc_id = (await s.execute(select(Document.id))).scalar_one()
    assert (await client.post(f"/documents/{doc_id}/delete")).status_code == 403


@pytest.mark.db
async def test_account_page_and_wrong_password(
    client: httpx.AsyncClient, session_factory: SessionFactory
) -> None:
    await sample_run(client, session_factory)
    page = await client.get("/account")
    assert page.status_code == 200 and "u@b.vn" in page.text and "Xóa tài khoản" in page.text
    token = await page_csrf(client, "/account")
    response = await client.post(
        "/account/delete", data={"csrf_token": token, "password": "sai-roi-nhe"}
    )
    assert response.status_code == 400 and "Mật khẩu không đúng" in response.text
    async with session_factory() as s:
        failed = select(func.count()).where(LoginAttempt.succeeded.is_(False))
        assert await s.scalar(failed) == 1  # tính vào giới hạn đăng nhập


@pytest.mark.db
async def test_account_delete_logs_out(
    client: httpx.AsyncClient, session_factory: SessionFactory
) -> None:
    await sample_run(client, session_factory)
    token = await page_csrf(client, "/account")
    response = await client.post(
        "/account/delete", data={"csrf_token": token, "password": PASSWORD}
    )
    assert response.status_code == 303 and response.headers["location"] == "/login"
    assert (await client.get("/documents")).status_code == 303
    async with session_factory() as s:
        assert await s.scalar(select(func.count()).select_from(User)) == 0


@pytest.mark.db
async def test_account_page_creates_token_shown_once_and_revokes(
    client: httpx.AsyncClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    import re

    from sqlalchemy import select

    from citeproof.db.models import ApiToken

    await login(client, session_factory)
    token = await page_csrf(client, "/account")
    created = await client.post(
        "/account/tokens", data={"csrf_token": token, "name": "Zotero", "days": "90"}
    )
    assert created.status_code == 200
    assert created.headers["cache-control"] == "no-store"
    match = re.search(r'<code class="api-token"[^>]*>(cp_[^<]+)</code>', created.text)
    assert match
    plain = match.group(1)
    page = (await client.get("/account")).text
    assert plain not in page and "Zotero" in page and plain[3:11] in page
    async with session_factory() as s:
        stored = (await s.execute(select(ApiToken))).scalar_one()
    revoked = await client.post(f"/account/tokens/{stored.id}/revoke", data={"csrf_token": token})
    assert revoked.status_code == 303
    async with session_factory() as s:
        assert (await s.get(ApiToken, stored.id)).revoked_at is not None  # type: ignore[union-attr]
