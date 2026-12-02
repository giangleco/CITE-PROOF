"""Xác thực REST API: Bearer token hoặc cookie phiên + X-CSRF-Token; lỗi JSON (chức năng #10)."""

import uuid

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from citeproof.core.enums import UserRole
from citeproof.services import admin, api_tokens
from tests.services.helpers import new_user
from tests.web.conftest import login, make_account

SessionFactory = async_sessionmaker[AsyncSession]
pytestmark = pytest.mark.db


async def _token(session_factory: SessionFactory, email: str = "api@b.vn") -> str:
    async with session_factory() as s:
        user = await new_user(s, email)
        _, plain = await api_tokens.create_token(s, user=user, name="cli", expires_in_days=None)
        await s.commit()
    return plain


async def test_bearer_auth_returns_me(
    client: httpx.AsyncClient, session_factory: SessionFactory
) -> None:
    plain = await _token(session_factory)
    response = await client.get("/api/v1/me", headers={"Authorization": f"Bearer {plain}"})
    assert response.status_code == 200
    body = response.json()
    assert body["email"] == "api@b.vn" and body["role"] == "user"
    assert body["consent_required"] is True


@pytest.mark.parametrize("header", [None, "Bearer cp_khong-hop-le", "Basic abc"])
async def test_missing_or_invalid_auth_is_401_json(
    client: httpx.AsyncClient, session_factory: SessionFactory, header: str | None
) -> None:
    headers = {"Authorization": header} if header else {}
    response = await client.get("/api/v1/me", headers=headers)
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "UNAUTHENTICATED"
    assert "location" not in response.headers


async def test_cookie_session_get_without_csrf(
    client: httpx.AsyncClient, session_factory: SessionFactory
) -> None:
    await login(client, session_factory)
    response = await client.get("/api/v1/me")
    assert response.status_code == 200 and response.json()["email"] == "u@b.vn"


async def test_cookie_session_post_needs_csrf_header(
    client: httpx.AsyncClient, session_factory: SessionFactory
) -> None:
    await login(client, session_factory, consented=False)
    refused = await client.post("/api/v1/me/consent")
    assert refused.status_code == 403
    assert refused.json()["error"]["code"] == "CSRF_FAILED"
    page = await client.get("/consent")
    import re

    token = re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)  # type: ignore[union-attr]
    ok = await client.post("/api/v1/me/consent", headers={"X-CSRF-Token": token})
    assert ok.status_code == 200 and ok.json()["consent_required"] is False


async def test_bearer_post_needs_no_csrf(
    client: httpx.AsyncClient, session_factory: SessionFactory
) -> None:
    plain = await _token(session_factory)
    response = await client.post("/api/v1/me/consent", headers={"Authorization": f"Bearer {plain}"})
    assert response.status_code == 200
    assert response.json()["consent_required"] is False


async def test_domain_errors_keep_their_code_and_html_pages_stay_html(
    client: httpx.AsyncClient, session_factory: SessionFactory
) -> None:
    plain = await _token(session_factory)
    missing = await client.get(
        f"/api/v1/runs/{uuid.uuid4()}", headers={"Authorization": f"Bearer {plain}"}
    )
    assert missing.status_code == 404 and missing.json()["error"]["code"] == "NOT_FOUND"
    await make_account(session_factory, email="h@b.vn")
    await login(client, session_factory, email="w@b.vn")
    page = await client.get(f"/runs/{uuid.uuid4()}")
    assert page.status_code == 404 and page.headers["content-type"].startswith("text/html")


async def test_openapi_lists_only_api_routes_and_docs_are_off(client: httpx.AsyncClient) -> None:
    schema = await client.get("/api/v1/openapi.json")
    assert schema.status_code == 200
    paths = list(schema.json()["paths"])
    assert paths and all(path.startswith("/api/v1/") for path in paths)
    assert "/admin/users" not in paths
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert (await client.get(path)).status_code == 404, path


async def test_locked_user_rejected_on_api_bearer_and_session(
    client: httpx.AsyncClient, session_factory: SessionFactory
) -> None:
    target = await login(client, session_factory, email="bi-khoa@b.vn")
    async with session_factory() as s:
        actor = await new_user(s, "ad@b.vn", UserRole.ADMIN)
        _, plain = await api_tokens.create_token(s, user=target, name="cli", expires_in_days=None)
        await s.commit()
        await admin.set_user_active(s, actor=actor, user_id=target.id, is_active=False)
        await s.commit()

    session_resp = await client.get("/api/v1/me")
    assert session_resp.status_code == 401
    assert session_resp.json()["error"]["code"] == "UNAUTHENTICATED"

    bearer_resp = await client.get("/api/v1/me", headers={"Authorization": f"Bearer {plain}"})
    assert bearer_resp.status_code == 401
    assert bearer_resp.json()["error"]["code"] == "UNAUTHENTICATED"
