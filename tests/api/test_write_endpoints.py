"""Endpoint ghi của REST API: đồng ý, tài liệu, lần chạy, nguồn, phản hồi, tài khoản (#10)."""

import uuid

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from citeproof.core.enums import RunStatus, UserRole
from citeproof.core.settings import Settings
from citeproof.db.models import Document, User, VerificationRun
from citeproof.pipeline.config import RunConfig
from citeproof.services import api_tokens, auth
from tests.files import PDF_BYTES
from tests.services.helpers import set_run

SessionFactory = async_sessionmaker[AsyncSession]
pytestmark = pytest.mark.db
PASSWORD = "mat-khau-du-dai"
TEXT = {
    "title": "Chương 2",
    "body": "Câu có trích dẫn [1].",
    "references": "[1] Tác giả (2020). Bài.",
}


async def _bearer(
    session_factory: SessionFactory,
    settings: Settings,
    *,
    email: str = "api@b.vn",
    role: UserRole = UserRole.USER,
    consented: bool = True,
) -> dict[str, str]:
    async with session_factory() as s:
        user = await auth.create_user(
            s, email=email, password=PASSWORD, display_name="A", role=role
        )
        if consented:
            await auth.record_consent(s, user, settings)
        _, plain = await api_tokens.create_token(s, user=user, name="cli", expires_in_days=None)
        await s.commit()
    return {"Authorization": f"Bearer {plain}"}


async def test_llm_work_needs_consent(
    client: httpx.AsyncClient, session_factory: SessionFactory, web_settings: Settings
) -> None:
    headers = await _bearer(session_factory, web_settings, consented=False)
    refused = await client.post("/api/v1/documents/text", json=TEXT, headers=headers)
    assert refused.status_code == 403 and refused.json()["error"]["code"] == "CONSENT_REQUIRED"
    assert (await client.post("/api/v1/me/consent", headers=headers)).status_code == 200
    created = await client.post("/api/v1/documents/text", json=TEXT, headers=headers)
    assert created.status_code == 201
    assert set(created.json()) == {"document_id", "run_id"}


async def test_upload_file_and_errors(
    client: httpx.AsyncClient, session_factory: SessionFactory, web_settings: Settings
) -> None:
    headers = await _bearer(session_factory, web_settings)
    ok = await client.post(
        "/api/v1/documents",
        files={"file": ("bai.pdf", PDF_BYTES, "application/pdf")},
        headers=headers,
    )
    assert ok.status_code == 201
    wrong = await client.post(
        "/api/v1/documents", files={"file": ("x.txt", b"plain text", "text/plain")}, headers=headers
    )
    assert wrong.status_code == 400 and wrong.json()["error"]["code"]
    missing = await client.post("/api/v1/documents", headers=headers)
    assert missing.status_code == 400


async def test_new_run_options_admin_only_and_conflict(
    client: httpx.AsyncClient, session_factory: SessionFactory, web_settings: Settings
) -> None:
    admin = await _bearer(session_factory, web_settings, email="ad@b.vn", role=UserRole.ADMIN)
    created = (await client.post("/api/v1/documents/text", json=TEXT, headers=admin)).json()
    busy = await client.post(
        f"/api/v1/documents/{created['document_id']}/runs", json={}, headers=admin
    )
    assert busy.status_code == 409
    async with session_factory() as s:
        await set_run(s, uuid.UUID(created["run_id"]), status=RunStatus.COMPLETED)
    options = {"variant": "V3", "cross_lingual": "X1", "resolver_enabled": True}
    rerun = await client.post(
        f"/api/v1/documents/{created['document_id']}/runs", json=options, headers=admin
    )
    assert rerun.status_code == 201
    async with session_factory() as s:
        run = await s.get(VerificationRun, uuid.UUID(rerun.json()["run_id"]))
    config = RunConfig.load(run.config)  # type: ignore[union-attr]
    assert (config.variant.value, config.cross_lingual) == ("V3", "X1")
    assert config.agents["reference_resolver"].enabled is True

    user = await _bearer(session_factory, web_settings, email="u2@b.vn")
    mine = (
        await client.post("/api/v1/documents/text", json={**TEXT, **options}, headers=user)
    ).json()
    async with session_factory() as s:
        run = await s.get(VerificationRun, uuid.UUID(mine["run_id"]))
    assert RunConfig.load(run.config).variant.value == "V2"  # type: ignore[union-attr]


async def test_cancel_resume_and_ownership(
    client: httpx.AsyncClient, session_factory: SessionFactory, web_settings: Settings
) -> None:
    headers = await _bearer(session_factory, web_settings)
    run_id = (await client.post("/api/v1/documents/text", json=TEXT, headers=headers)).json()[
        "run_id"
    ]
    cancelled = await client.post(f"/api/v1/runs/{run_id}/cancel", headers=headers)
    assert cancelled.status_code == 200 and cancelled.json()["status"] == "CANCELLED"
    again = await client.post(f"/api/v1/runs/{run_id}/cancel", headers=headers)
    assert again.status_code == 200  # đã hủy: không làm gì
    resume = await client.post(f"/api/v1/runs/{run_id}/resume", headers=headers)
    assert resume.status_code == 400
    other = await _bearer(session_factory, web_settings, email="other@b.vn")
    for path in ("cancel", "resume", "reverify", "retry-lookups"):
        response = await client.post(f"/api/v1/runs/{run_id}/{path}", headers=other)
        assert response.status_code == 404, path
    upload = await client.post(
        f"/api/v1/runs/{run_id}/reference-entries/{uuid.uuid4()}/source-file",
        files={"file": ("s.pdf", PDF_BYTES, "application/pdf")},
        headers=other,
    )
    assert upload.status_code == 404


async def test_delete_document_and_account(
    client: httpx.AsyncClient, session_factory: SessionFactory, web_settings: Settings
) -> None:
    headers = await _bearer(session_factory, web_settings)
    document_id = (await client.post("/api/v1/documents/text", json=TEXT, headers=headers)).json()[
        "document_id"
    ]
    assert (
        await client.delete(f"/api/v1/documents/{document_id}", headers=headers)
    ).status_code == 204
    assert (
        await client.get(f"/api/v1/documents/{document_id}", headers=headers)
    ).status_code == 404
    wrong = await client.request("DELETE", "/api/v1/me", json={"password": "sai"}, headers=headers)
    # Sai mật khẩu không phải token hỏng: 400, không phải 401
    assert wrong.status_code == 400 and wrong.json()["error"]["code"] == "WRONG_PASSWORD"
    gone = await client.request(
        "DELETE", "/api/v1/me", json={"password": PASSWORD}, headers=headers
    )
    assert gone.status_code == 204
    async with session_factory() as s:
        assert (await s.execute(select(User).where(User.email == "api@b.vn"))).first() is None or (
            (await s.execute(select(User.deleted_at).where(User.email == "api@b.vn"))).scalar()
        )
        assert (await s.execute(select(Document))).first() is None


async def test_cookie_auth_post_requires_csrf(
    client: httpx.AsyncClient, session_factory: SessionFactory
) -> None:
    from tests.web.conftest import login

    await login(client, session_factory)
    response = await client.post("/api/v1/documents/text", json=TEXT)
    assert response.status_code == 403 and response.json()["error"]["code"] == "CSRF_FAILED"


async def test_delete_me_wrong_passwords_hit_login_lockout(
    client: httpx.AsyncClient, session_factory: SessionFactory, web_settings: Settings
) -> None:
    """Token lộ không dùng được để dò mật khẩu: lần sai được tính như đăng nhập sai."""
    headers = await _bearer(session_factory, web_settings)
    for _ in range(web_settings.login_max_failures_per_email):
        wrong = await client.request(
            "DELETE", "/api/v1/me", json={"password": "sai-roi"}, headers=headers
        )
        assert wrong.status_code == 400
    blocked = await client.request(
        "DELETE", "/api/v1/me", json={"password": PASSWORD}, headers=headers
    )
    assert blocked.status_code == 429 and blocked.json()["error"]["code"] == "RATE_LIMITED"
    async with session_factory() as s:
        deleted_at = (
            await s.execute(select(User.deleted_at).where(User.email == "api@b.vn"))
        ).scalar_one()
    assert deleted_at is None


async def test_validation_errors_list_fields_without_echoing_input(
    client: httpx.AsyncClient, session_factory: SessionFactory, web_settings: Settings
) -> None:
    headers = await _bearer(session_factory, web_settings)
    bad = await client.post(
        "/api/v1/documents/text", json={**TEXT, "cross_lingual": "X9"}, headers=headers
    )
    assert bad.status_code == 400
    error = bad.json()["error"]
    assert error["code"] == "INVALID_INPUT" and "Quay lại" not in error["message"]
    assert [e["loc"] for e in error["details"]["errors"]] == [["body", "cross_lingual"]]
    secret = await client.request(
        "DELETE", "/api/v1/me", json={"password": ["bí mật"]}, headers=headers
    )
    assert secret.status_code == 400 and "bí mật" not in secret.text
    assert secret.json()["error"]["details"]["errors"][0]["loc"] == ["body", "password"]


async def test_start_run_without_body_uses_defaults(
    client: httpx.AsyncClient, session_factory: SessionFactory, web_settings: Settings
) -> None:
    headers = await _bearer(session_factory, web_settings)
    created = (await client.post("/api/v1/documents/text", json=TEXT, headers=headers)).json()
    async with session_factory() as s:
        await set_run(s, uuid.UUID(created["run_id"]), status=RunStatus.COMPLETED)
    rerun = await client.post(f"/api/v1/documents/{created['document_id']}/runs", headers=headers)
    assert rerun.status_code == 201 and set(rerun.json()) == {"run_id"}
