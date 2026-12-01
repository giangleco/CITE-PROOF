"""Trang quản trị: tạo người dùng, tạo và thu hồi mã mời (chức năng #6)."""

import re

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from citeproof.core.enums import UserRole
from citeproof.db.models import Invite, User
from citeproof.services import auth
from tests.web.conftest import csrf_token_in, login, page_csrf

SessionFactory = async_sessionmaker[AsyncSession]
pytestmark = pytest.mark.db
NEW_PASSWORD = "mat-khau-moi-du-dai"
_CODE_RE = re.compile(r'<code class="invite-code"[^>]*>([^<]+)</code>')


async def _admin(client: httpx.AsyncClient, session_factory: SessionFactory) -> User:
    return await login(client, session_factory, email="ad@b.vn", role=UserRole.ADMIN)


@pytest.mark.parametrize("path", ["/admin", "/admin/users", "/admin/invites"])
async def test_non_admin_gets_404(
    client: httpx.AsyncClient, session_factory: SessionFactory, path: str
) -> None:
    await login(client, session_factory)
    assert (await client.get(path)).status_code == 404


async def test_non_admin_posts_get_404(
    client: httpx.AsyncClient, session_factory: SessionFactory
) -> None:
    await login(client, session_factory)
    token = await page_csrf(client, "/documents")
    for path in ("/admin/users", "/admin/invites"):
        response = await client.post(path, data={"csrf_token": token, "days": "14"})
        assert response.status_code == 404


async def test_admin_root_redirects_to_users(
    client: httpx.AsyncClient, session_factory: SessionFactory
) -> None:
    await _admin(client, session_factory)
    response = await client.get("/admin")
    assert response.status_code == 303
    assert response.headers["location"] == "/admin/users"


async def test_admin_creates_user(
    client: httpx.AsyncClient, session_factory: SessionFactory
) -> None:
    await _admin(client, session_factory)
    token = await page_csrf(client, "/admin/users")
    response = await client.post(
        "/admin/users",
        data={
            "csrf_token": token,
            "email": "Moi@B.vn",
            "display_name": "Người mới",
            "password": NEW_PASSWORD,
            "password_confirm": NEW_PASSWORD,
            "role": "user",
        },
    )
    assert response.status_code == 303
    page = (await client.get(response.headers["location"])).text
    assert "moi@b.vn" in page
    assert NEW_PASSWORD not in page
    async with session_factory() as s:
        user = (await s.execute(select(User).where(User.email == "moi@b.vn"))).scalar_one()
    assert user.role == UserRole.USER.value
    assert auth.verify_password(user.password_hash, NEW_PASSWORD)


async def test_admin_creates_admin_role(
    client: httpx.AsyncClient, session_factory: SessionFactory
) -> None:
    await _admin(client, session_factory)
    token = await page_csrf(client, "/admin/users")
    data = {
        "csrf_token": token,
        "email": "nc@b.vn",
        "password": NEW_PASSWORD,
        "password_confirm": NEW_PASSWORD,
        "role": "admin",
    }
    assert (await client.post("/admin/users", data=data)).status_code == 303
    async with session_factory() as s:
        user = (await s.execute(select(User).where(User.email == "nc@b.vn"))).scalar_one()
    assert user.role == UserRole.ADMIN.value


async def test_admin_create_user_errors_keep_form_without_password(
    client: httpx.AsyncClient, session_factory: SessionFactory
) -> None:
    await _admin(client, session_factory)
    token = await page_csrf(client, "/admin/users")
    duplicate = await client.post(
        "/admin/users",
        data={
            "csrf_token": token,
            "email": "ad@b.vn",
            "password": NEW_PASSWORD,
            "password_confirm": NEW_PASSWORD,
            "role": "user",
        },
    )
    assert duplicate.status_code == 400
    assert "Email này đã có tài khoản." in duplicate.text
    assert NEW_PASSWORD not in duplicate.text
    short = await client.post(
        "/admin/users",
        data={
            "csrf_token": token,
            "email": "x@b.vn",
            "password": "ngan",
            "password_confirm": "ngan",
            "role": "user",
        },
    )
    assert short.status_code == 400
    assert 'value="x@b.vn"' in short.text
    bad_role = await client.post(
        "/admin/users",
        data={
            "csrf_token": token,
            "email": "y@b.vn",
            "password": NEW_PASSWORD,
            "password_confirm": NEW_PASSWORD,
            "role": "root",
        },
    )
    assert bad_role.status_code == 400


async def test_admin_create_invite_shows_code_once_and_it_registers(
    client: httpx.AsyncClient, session_factory: SessionFactory
) -> None:
    await _admin(client, session_factory)
    token = await page_csrf(client, "/admin/invites")
    response = await client.post("/admin/invites", data={"csrf_token": token, "days": "7"})
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    match = _CODE_RE.search(response.text)
    assert match, "trang không hiện mã mời mới"
    code = match.group(1)
    async with session_factory() as s:
        invite = (await s.execute(select(Invite))).scalar_one()
    assert invite.code_hash != code and invite.code_hash == auth._sha256(code)
    assert code not in (await client.get("/admin/invites")).text

    anonymous = httpx.AsyncClient(transport=client._transport, base_url="http://test")
    async with anonymous:
        page = await anonymous.get("/register")
        registered = await anonymous.post(
            "/register",
            data={
                "csrf_token": csrf_token_in(page.text),
                "code": code,
                "email": "khach@b.vn",
                "display_name": "Khách",
                "password": NEW_PASSWORD,
            },
        )
    assert registered.status_code == 303
    assert "khach@b.vn" in (await client.get("/admin/invites")).text


@pytest.mark.parametrize("days", ["0", "91", "abc", ""])
async def test_admin_invite_days_out_of_range(
    client: httpx.AsyncClient, session_factory: SessionFactory, days: str
) -> None:
    await _admin(client, session_factory)
    token = await page_csrf(client, "/admin/invites")
    response = await client.post("/admin/invites", data={"csrf_token": token, "days": days})
    assert response.status_code == 400
    async with session_factory() as s:
        assert (await s.execute(select(Invite))).first() is None


async def test_admin_revokes_invite(
    client: httpx.AsyncClient, session_factory: SessionFactory
) -> None:
    await _admin(client, session_factory)
    async with session_factory() as s:
        await auth.create_invite(s, created_by=None)
        await s.commit()
        invite_id = (await s.execute(select(Invite.id))).scalar_one()
    token = await page_csrf(client, "/admin/invites")
    response = await client.post(f"/admin/invites/{invite_id}/revoke", data={"csrf_token": token})
    assert response.status_code == 303
    async with session_factory() as s:
        invite = await s.get(Invite, invite_id)
    assert invite is not None and invite.expires_at is not None
    again = await client.post(f"/admin/invites/{invite_id}/revoke", data={"csrf_token": token})
    assert again.status_code == 409


async def test_admin_posts_require_csrf(
    client: httpx.AsyncClient, session_factory: SessionFactory
) -> None:
    await _admin(client, session_factory)
    assert (await client.post("/admin/invites", data={"days": "7"})).status_code == 403
    assert (await client.post("/admin/users", data={"email": "z@b.vn"})).status_code == 403


async def test_nav_shows_admin_link_only_for_admin(
    client: httpx.AsyncClient, session_factory: SessionFactory
) -> None:
    await login(client, session_factory)
    assert 'href="/admin/users"' not in (await client.get("/documents")).text
    client.cookies.clear()
    await _admin(client, session_factory)
    assert 'href="/admin/users"' in (await client.get("/documents")).text


async def test_admin_create_user_requires_matching_confirmation(
    client: httpx.AsyncClient, session_factory: SessionFactory
) -> None:
    await _admin(client, session_factory)
    token = await page_csrf(client, "/admin/users")
    response = await client.post(
        "/admin/users",
        data={
            "csrf_token": token,
            "email": "go-nham@b.vn",
            "password": NEW_PASSWORD,
            "password_confirm": NEW_PASSWORD + "x",
            "role": "user",
        },
    )
    assert response.status_code == 400
    assert "Hai mật khẩu không khớp." in response.text
    async with session_factory() as s:
        assert (await s.execute(select(User).where(User.email == "go-nham@b.vn"))).first() is None
