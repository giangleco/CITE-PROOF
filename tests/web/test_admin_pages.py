"""Trang quản trị: tạo người dùng, tạo và thu hồi mã mời (chức năng #6)."""

import re
import uuid

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from citeproof.core.enums import UserRole
from citeproof.db.models import Document, Invite, User, VerificationRun
from citeproof.services import auth
from tests.web.conftest import PASSWORD, csrf_token_in, login, page_csrf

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


async def test_admin_locks_user_kicks_active_session_and_unlocks(
    client: httpx.AsyncClient, session_factory: SessionFactory
) -> None:
    admin_user = await _admin(client, session_factory)
    user_client = httpx.AsyncClient(transport=client._transport, base_url="http://test")
    async with user_client:
        target = await login(user_client, session_factory, email="hocvien@b.vn")
        assert (await user_client.get("/documents")).status_code == 200

        users_html = (await client.get("/admin/users")).text
        assert "Hoạt động" in users_html
        assert f'data-dialog="lock-user-{target.id}"' in users_html
        assert f'data-dialog="delete-user-{target.id}"' in users_html
        # Self-protection ở tầng UI: ẩn hoàn toàn nút khóa/xóa trên dòng của chính admin.
        assert f'data-dialog="lock-user-{admin_user.id}"' not in users_html
        assert f'data-dialog="delete-user-{admin_user.id}"' not in users_html

        token = csrf_token_in(users_html)
        locked = await client.post(f"/admin/users/{target.id}/lock", data={"csrf_token": token})
        assert locked.status_code == 303
        assert locked.headers["location"] == "/admin/users?done=locked"
        after_lock_html = (await client.get(locked.headers["location"])).text
        assert "Đã khóa tài khoản." in after_lock_html
        assert "Đã khóa" in after_lock_html
        assert f'action="/admin/users/{target.id}/unlock"' in after_lock_html

        # Phiên đang hoạt động bị thu hồi ngay lập tức cả với GET thường và HTMX.
        kicked = await user_client.get("/documents")
        assert kicked.status_code == 303
        assert kicked.headers["location"].startswith("/login")
        htmx_kicked = await user_client.get("/documents", headers={"HX-Request": "true"})
        assert htmx_kicked.headers.get("hx-redirect") == "/login"

        # Đăng nhập lại khi đang bị khóa bị từ chối rõ ràng.
        login_html = (await user_client.get("/login")).text
        blocked_login = await user_client.post(
            "/login",
            data={
                "email": "hocvien@b.vn",
                "password": PASSWORD,
                "csrf_token": csrf_token_in(login_html),
            },
        )
        assert blocked_login.status_code == 401
        assert "Tài khoản đã bị khóa" in blocked_login.text

        # Admin mở khóa lại -> người dùng đăng nhập và truy cập bình thường.
        unlocked = await client.post(f"/admin/users/{target.id}/unlock", data={"csrf_token": token})
        assert unlocked.status_code == 303
        assert unlocked.headers["location"] == "/admin/users?done=unlocked"
        assert "Đã mở khóa tài khoản." in (await client.get(unlocked.headers["location"])).text

        fresh_login = (await user_client.get("/login")).text
        relogged = await user_client.post(
            "/login",
            data={
                "email": "hocvien@b.vn",
                "password": PASSWORD,
                "csrf_token": csrf_token_in(fresh_login),
            },
        )
        assert relogged.status_code == 303
        assert (await user_client.get("/documents")).status_code == 200


async def test_admin_deletes_user_cleans_data_and_kicks_session(
    client: httpx.AsyncClient, session_factory: SessionFactory
) -> None:
    await _admin(client, session_factory)
    user_client = httpx.AsyncClient(transport=client._transport, base_url="http://test")
    async with user_client:
        target = await login(user_client, session_factory, email="xoa@b.vn")
        doc_csrf = await page_csrf(user_client, "/documents")
        sample_resp = await user_client.post("/dev/sample", data={"csrf_token": doc_csrf})
        assert sample_resp.status_code == 303

        token = await page_csrf(client, "/admin/users")
        deleted = await client.post(f"/admin/users/{target.id}/delete", data={"csrf_token": token})
        assert deleted.status_code == 303
        assert deleted.headers["location"] == "/admin/users?done=deleted"
        after_html = (await client.get(deleted.headers["location"])).text
        assert "Đã xóa tài khoản vĩnh viễn." in after_html
        assert "xoa@b.vn" not in after_html

        kicked = await user_client.get("/documents")
        assert kicked.status_code == 303 and kicked.headers["location"].startswith("/login")

    async with session_factory() as s:
        assert await s.get(User, target.id) is None
        assert await s.scalar(select(func.count()).select_from(Document)) == 0
        assert await s.scalar(select(func.count()).select_from(VerificationRun)) == 0


async def test_admin_cannot_self_lock_unlock_or_delete_via_routes(
    client: httpx.AsyncClient, session_factory: SessionFactory
) -> None:
    admin_user = await _admin(client, session_factory)
    token = await page_csrf(client, "/admin/users")

    for action, expected in (
        ("lock", "Không thể tự khóa hoặc mở khóa tài khoản đang đăng nhập."),
        ("unlock", "Không thể tự khóa hoặc mở khóa tài khoản đang đăng nhập."),
        ("delete", "Không thể tự xóa tài khoản đang đăng nhập."),
    ):
        resp = await client.post(
            f"/admin/users/{admin_user.id}/{action}", data={"csrf_token": token}
        )
        assert resp.status_code == 409
        assert expected in resp.text

    # Cũng chặn admin hoạt động cuối cùng tự xóa qua trang /account/delete.
    acc_token = await page_csrf(client, "/account")
    self_del = await client.post(
        "/account/delete", data={"csrf_token": acc_token, "password": PASSWORD}
    )
    assert self_del.status_code == 409
    assert "quản trị viên đang hoạt động cuối cùng" in self_del.text


async def test_moderation_routes_enforce_admin_csrf_and_not_found(
    client: httpx.AsyncClient, session_factory: SessionFactory
) -> None:
    regular = await login(client, session_factory, email="thuong@b.vn")
    user_token = await page_csrf(client, "/documents")
    for action in ("lock", "unlock", "delete"):
        resp = await client.post(
            f"/admin/users/{regular.id}/{action}", data={"csrf_token": user_token}
        )
        assert resp.status_code == 404

    client.cookies.clear()
    await _admin(client, session_factory)
    for action in ("lock", "unlock", "delete"):
        assert (await client.post(f"/admin/users/{regular.id}/{action}")).status_code == 403

    admin_token = await page_csrf(client, "/admin/users")
    missing_id = uuid.uuid4()
    for action in ("lock", "unlock", "delete"):
        resp = await client.post(
            f"/admin/users/{missing_id}/{action}", data={"csrf_token": admin_token}
        )
        assert resp.status_code == 404
