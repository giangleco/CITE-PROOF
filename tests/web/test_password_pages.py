"""Trang quên mật khẩu, đặt lại mật khẩu, đổi mật khẩu (chức năng #5)."""

import email
import email.policy
import re
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from citeproof.core.settings import Settings
from citeproof.db.models import User, WebSession
from citeproof.services import auth
from tests.web.conftest import PASSWORD, client_for, csrf_token_in, login, make_account, page_csrf

SessionFactory = async_sessionmaker[AsyncSession]
pytestmark = pytest.mark.db
NEW = "mat-khau-moi-rat-dai"
PUBLIC = "https://citeproof.example.org"
_LINK_RE = re.compile(r"(https?://\S+/password/reset\?token=[A-Za-z0-9_-]+)")
_CSRF_VALUE_RE = re.compile(r'value="[A-Za-z0-9_-]{20,}"')


@pytest.fixture
def mail_settings(web_settings: Settings, tmp_path: Path) -> Settings:
    return web_settings.model_copy(
        update={
            "mail_backend": "file",
            "mail_dir": tmp_path / "mail",
            "mail_from": "no-reply@citeproof.example.org",
            "public_base_url": PUBLIC,
        }
    )


@pytest.fixture
async def mail_client(mail_settings: Settings, clean_db: None) -> AsyncIterator[httpx.AsyncClient]:
    async with client_for(mail_settings) as c:
        yield c


def _mails(settings: Settings) -> list[email.message.EmailMessage]:
    paths = sorted(settings.mail_dir.glob("*.eml")) if settings.mail_dir.exists() else []
    return [
        email.message_from_bytes(p.read_bytes(), policy=email.policy.default)  # type: ignore[misc]
        for p in paths
    ]


def _body(message: email.message.EmailMessage) -> str:
    part = message.get_body(preferencelist=("plain",))
    assert part is not None
    return str(part.get_content())


async def _forgot(client: httpx.AsyncClient, address: str, **kwargs: object) -> httpx.Response:
    token = await page_csrf(client, "/password/forgot")
    return await client.post(
        "/password/forgot",
        data={"csrf_token": token, "email": address},
        **kwargs,  # type: ignore[arg-type]
    )


async def test_login_page_links_forgot_password_when_mail_enabled(
    mail_client: httpx.AsyncClient,
) -> None:
    assert 'href="/password/forgot"' in (await mail_client.get("/login")).text


async def test_mail_disabled_hides_link_and_pages(
    client: httpx.AsyncClient, session_factory: SessionFactory
) -> None:
    assert 'href="/password/forgot"' not in (await client.get("/login")).text
    assert (await client.get("/password/forgot")).status_code == 404
    assert (await client.get("/password/reset?token=x")).status_code == 404


async def test_forgot_response_identical_for_known_and_unknown_email(
    mail_client: httpx.AsyncClient, session_factory: SessionFactory, mail_settings: Settings
) -> None:
    await make_account(session_factory)
    known = await _forgot(mail_client, "u@b.vn")
    unknown = await _forgot(mail_client, "khong-co@b.vn")
    assert known.status_code == unknown.status_code == 200
    assert _CSRF_VALUE_RE.sub("", known.text) == _CSRF_VALUE_RE.sub("", unknown.text)
    assert len(_mails(mail_settings)) == 1


async def test_forgot_link_uses_public_url_not_host_header(
    mail_client: httpx.AsyncClient, session_factory: SessionFactory, mail_settings: Settings
) -> None:
    await make_account(session_factory)
    await _forgot(mail_client, "u@b.vn", headers={"host": "evil.example"})
    [message] = _mails(mail_settings)
    body = _body(message)
    assert message["To"] == "u@b.vn"
    assert f"{PUBLIC}/password/reset?token=" in body
    assert "evil.example" not in body


async def test_reset_flow_end_to_end(
    mail_client: httpx.AsyncClient, session_factory: SessionFactory, mail_settings: Settings
) -> None:
    await make_account(session_factory)
    await _forgot(mail_client, "u@b.vn")
    match = _LINK_RE.search(_body(_mails(mail_settings)[0]))
    assert match
    path = match.group(1).removeprefix(PUBLIC)
    page = await mail_client.get(path)
    assert page.status_code == 200
    assert page.headers["cache-control"] == "no-store"
    token = path.split("token=", 1)[1]
    assert f'name="token" value="{token}"' in page.text
    response = await mail_client.post(
        "/password/reset",
        data={
            "csrf_token": csrf_token_in(page.text),
            "token": token,
            "password": NEW,
            "password_confirm": NEW,
        },
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/login?reset=1"
    login_page = await mail_client.get("/login?reset=1")
    assert "Đã đặt mật khẩu mới" in login_page.text
    logged_in = await mail_client.post(
        "/login",
        data={"email": "u@b.vn", "password": NEW, "csrf_token": csrf_token_in(login_page.text)},
    )
    assert logged_in.status_code == 303
    reuse = await mail_client.get(path)
    assert reuse.status_code == 400


async def test_reset_page_bad_token_shows_error(mail_client: httpx.AsyncClient) -> None:
    response = await mail_client.get("/password/reset?token=khong-hop-le")
    assert response.status_code == 400
    assert "Liên kết đặt lại mật khẩu không hợp lệ hoặc đã hết hạn." in response.text


async def test_reset_post_mismatch_keeps_token_usable(
    mail_client: httpx.AsyncClient, session_factory: SessionFactory, mail_settings: Settings
) -> None:
    await make_account(session_factory)
    await _forgot(mail_client, "u@b.vn")
    match = _LINK_RE.search(_body(_mails(mail_settings)[0]))
    assert match
    path = match.group(1).removeprefix(PUBLIC)
    page = await mail_client.get(path)
    token = path.split("token=", 1)[1]
    response = await mail_client.post(
        "/password/reset",
        data={
            "csrf_token": csrf_token_in(page.text),
            "token": token,
            "password": NEW,
            "password_confirm": NEW + "x",
        },
    )
    assert response.status_code == 400
    assert "Hai mật khẩu không khớp." in response.text
    assert (await mail_client.get(path)).status_code == 200


async def test_password_posts_require_csrf(mail_client: httpx.AsyncClient) -> None:
    assert (await mail_client.post("/password/forgot", data={"email": "u@b.vn"})).status_code == 403
    response = await mail_client.post("/password/reset", data={"token": "x", "password": NEW})
    assert response.status_code == 403


async def test_account_change_password(
    client: httpx.AsyncClient, session_factory: SessionFactory, web_settings: Settings
) -> None:
    user = await login(client, session_factory)
    async with session_factory() as s:
        await auth.create_session(s, web_settings, user_id=user.id)
        await s.commit()
    token = await page_csrf(client, "/account")
    response = await client.post(
        "/account/password",
        data={
            "csrf_token": token,
            "current_password": PASSWORD,
            "password": NEW,
            "password_confirm": NEW,
        },
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/account?password=changed"
    assert "Đã đổi mật khẩu." in (await client.get("/account?password=changed")).text
    async with session_factory() as s:
        refreshed = (await s.execute(select(User).where(User.id == user.id))).scalar_one()
        sessions = await s.scalar(select(func.count()).select_from(WebSession))
    assert auth.verify_password(refreshed.password_hash, NEW)
    assert sessions == 1


async def test_account_change_password_errors(
    client: httpx.AsyncClient, session_factory: SessionFactory
) -> None:
    await login(client, session_factory)
    token = await page_csrf(client, "/account")
    wrong = await client.post(
        "/account/password",
        data={
            "csrf_token": token,
            "current_password": "sai-mat-khau-roi",
            "password": NEW,
            "password_confirm": NEW,
        },
    )
    assert wrong.status_code == 400
    assert "Mật khẩu hiện tại không đúng." in wrong.text
    mismatch = await client.post(
        "/account/password",
        data={
            "csrf_token": token,
            "current_password": PASSWORD,
            "password": NEW,
            "password_confirm": "khac-hoan-toan-nhe",
        },
    )
    assert mismatch.status_code == 400
    assert "Hai mật khẩu không khớp." in mismatch.text
    assert (await client.post("/account/password", data={"password": NEW})).status_code == 403


async def test_forgot_failure_in_background_does_not_change_response(
    mail_client: httpx.AsyncClient,
    session_factory: SessionFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from citeproof.services import password as password_service

    await make_account(session_factory)
    normal = await _forgot(mail_client, "u@b.vn")

    async def broken(*_: object, **__: object) -> None:
        raise RuntimeError("db down")

    monkeypatch.setattr(password_service, "request_reset", broken)
    failing = await _forgot(mail_client, "u@b.vn")
    assert failing.status_code == normal.status_code == 200
    assert _CSRF_VALUE_RE.sub("", failing.text) == _CSRF_VALUE_RE.sub("", normal.text)


async def test_logged_in_user_can_reset_password(
    mail_settings: Settings, clean_db: None, session_factory: SessionFactory
) -> None:
    async with client_for(mail_settings) as c:
        await login(c, session_factory)
        response = await _forgot(c, "u@b.vn")
        assert response.status_code == 200
        match = _LINK_RE.search(_body(_mails(mail_settings)[0]))
        assert match
        path = match.group(1).removeprefix(PUBLIC)
        page = await c.get(path)
        token = path.split("token=", 1)[1]
        done = await c.post(
            "/password/reset",
            data={
                "csrf_token": csrf_token_in(page.text),
                "token": token,
                "password": NEW,
                "password_confirm": NEW,
            },
        )
    assert done.status_code == 303
    assert done.headers["location"] == "/login?reset=1"


async def test_stale_session_cookie_does_not_block_reset(
    mail_settings: Settings, clean_db: None, session_factory: SessionFactory
) -> None:
    async with client_for(mail_settings) as c:
        await login(c, session_factory)
        async with session_factory() as s:
            await s.execute(WebSession.__table__.delete())
            await s.commit()
        page = await c.get("/password/forgot")
        assert page.status_code == 200
        response = await c.post(
            "/password/forgot", data={"csrf_token": csrf_token_in(page.text), "email": "u@b.vn"}
        )
    assert response.status_code == 200
    assert len(_mails(mail_settings)) == 1
