"""Quản trị người dùng và mã mời trên web (chức năng #6)."""

import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from citeproof.core.enums import FeedbackVerdict, UserRole
from citeproof.core.errors import AuthError, ConflictError, InputError, NotFoundError
from citeproof.core.settings import Settings
from citeproof.db.models import (
    ClaimVerification,
    Document,
    Feedback,
    Invite,
    LLMCall,
    PasswordResetToken,
    User,
    VerificationRun,
    WebSession,
)
from citeproof.services import admin, api_tokens, auth, deletion, documents, feedback, password
from citeproof.services.sample import seed_sample
from citeproof.storage import LocalStorage
from tests.files import PDF_BYTES
from tests.services.helpers import new_user

SessionFactory = async_sessionmaker[AsyncSession]
pytestmark = pytest.mark.db


async def _invite_id(s: AsyncSession, code: str) -> uuid.UUID:
    return (
        await s.execute(select(Invite.id).where(Invite.code_hash == auth._sha256(code)))
    ).scalar_one()


async def test_list_invites_status_and_people(
    session_factory: SessionFactory, clean_db: None
) -> None:
    async with session_factory() as s:
        creator = await new_user(s, "ad@b.vn", UserRole.ADMIN)
        active = await auth.create_invite(s, created_by=creator.id)
        used = await auth.create_invite(s, created_by=creator.id)
        await auth.create_invite(s, created_by=None, expires_in_days=-1)
        await auth.register_with_invite(
            s, code=used, email="moi@b.vn", password="mat-khau-du-dai", display_name="Mới"
        )
        await s.commit()
        rows = await admin.list_invites(s)
        active_id = await _invite_id(s, active)
    by_status = {row.status: row for row in rows}
    assert sorted(by_status) == ["active", "expired", "used"]
    assert by_status["used"].used_by_email == "moi@b.vn"
    assert by_status["active"].created_by_email == "ad@b.vn"
    assert by_status["active"].id == active_id
    assert by_status["expired"].created_by_email is None


async def test_revoke_active_invite_blocks_registration(
    session_factory: SessionFactory, clean_db: None
) -> None:
    async with session_factory() as s:
        code = await auth.create_invite(s, created_by=None)
        await s.commit()
        await admin.revoke_invite(s, await _invite_id(s, code))  # type: ignore[arg-type]
        await s.commit()
        [row] = await admin.list_invites(s)
        assert row.status == "expired"
        with pytest.raises(InputError) as exc:
            await auth.register_with_invite(
                s, code=code, email="x@b.vn", password="mat-khau-du-dai", display_name="X"
            )
    assert exc.value.code == "INVITE_INVALID"


async def test_revoke_used_invite_conflicts(
    session_factory: SessionFactory, clean_db: None
) -> None:
    async with session_factory() as s:
        code = await auth.create_invite(s, created_by=None)
        await auth.register_with_invite(
            s, code=code, email="x@b.vn", password="mat-khau-du-dai", display_name="X"
        )
        await s.commit()
        with pytest.raises(ConflictError):
            await admin.revoke_invite(s, await _invite_id(s, code))  # type: ignore[arg-type]


async def test_revoke_missing_invite_not_found(
    session_factory: SessionFactory, clean_db: None
) -> None:
    async with session_factory() as s:
        with pytest.raises(NotFoundError):
            await admin.revoke_invite(s, uuid.uuid4())


async def test_list_users_excludes_deleted_newest_first(
    session_factory: SessionFactory, clean_db: None
) -> None:
    async with session_factory() as s:
        first = await new_user(s, "a@b.vn")
        await new_user(s, "b@b.vn", UserRole.ADMIN)
        gone = await new_user(s, "c@b.vn")
        await s.execute(update(User).where(User.id == gone.id).values(deleted_at=datetime.now(UTC)))
        await s.execute(
            update(User)
            .where(User.id == first.id)
            .values(created_at=datetime(2026, 1, 1, tzinfo=UTC))
        )
        await s.commit()
        rows = await admin.list_users(s)
    assert [row.email for row in rows] == ["b@b.vn", "a@b.vn"]
    assert rows[0].role == UserRole.ADMIN.value
    assert all(row.is_active for row in rows)


async def test_lock_and_unlock_user_revokes_sessions_tokens_and_reset_links(
    session_factory: SessionFactory, clean_db: None, settings: Settings
) -> None:
    async with session_factory() as s:
        actor = await new_user(s, "ad@b.vn", UserRole.ADMIN)
        target = await new_user(s, "u@b.vn")
        session_token = await auth.create_session(s, settings, user_id=target.id)
        _, api_plain = await api_tokens.create_token(s, user=target, name="CLI", expires_in_days=30)
        mail = await password.request_reset(s, settings, email=target.email)
        assert mail is not None
        await s.commit()

        await admin.set_user_active(s, actor=actor, user_id=target.id, is_active=False)
        await s.commit()

        rows = {row.email: row for row in await admin.list_users(s)}
        assert rows["u@b.vn"].is_active is False
        assert await auth.load_session(s, settings, session_token) is None
        session_count = await s.scalar(
            select(func.count()).select_from(WebSession).where(WebSession.user_id == target.id)
        )
        assert session_count == 0
        pending_resets = await s.scalar(
            select(func.count())
            .select_from(PasswordResetToken)
            .where(PasswordResetToken.user_id == target.id, PasswordResetToken.used_at.is_(None))
        )
        assert pending_resets == 0
        assert await api_tokens.authenticate_token(s, api_plain) is None
        assert await password.request_reset(s, settings, email=target.email) is None

        with pytest.raises(AuthError) as locked_exc:
            await auth.authenticate(
                s, settings, email=target.email, password="mat-khau-du-dai", ip="10.0.0.1"
            )
        assert locked_exc.value.code == "ACCOUNT_LOCKED"

        with pytest.raises(AuthError) as bad_pw_exc:
            await auth.authenticate(
                s, settings, email=target.email, password="sai-mat-khau-roi", ip="10.0.0.1"
            )
        assert bad_pw_exc.value.code == "INVALID_CREDENTIALS"

        await admin.set_user_active(s, actor=actor, user_id=target.id, is_active=True)
        await s.commit()

        restored = await auth.authenticate(
            s, settings, email=target.email, password="mat-khau-du-dai", ip="10.0.0.1"
        )
        assert restored.id == target.id
        assert (await api_tokens.authenticate_token(s, api_plain)) is not None


async def test_self_moderation_guardrails(
    session_factory: SessionFactory, clean_db: None, settings: Settings
) -> None:
    storage = LocalStorage(settings.storage_dir)
    async with session_factory() as s:
        actor = await new_user(s, "ad@b.vn", UserRole.ADMIN)
        await new_user(s, "ad2@b.vn", UserRole.ADMIN)

        for active in (False, True):
            with pytest.raises(ConflictError) as exc:
                await admin.set_user_active(s, actor=actor, user_id=actor.id, is_active=active)
            assert exc.value.code == "SELF_ACTION_FORBIDDEN"

        with pytest.raises(ConflictError) as del_exc:
            await admin.delete_user(s, storage, actor=actor, user_id=actor.id)
        assert del_exc.value.code == "SELF_ACTION_FORBIDDEN"


async def test_last_active_admin_protection(
    session_factory: SessionFactory, clean_db: None, settings: Settings
) -> None:
    storage = LocalStorage(settings.storage_dir)
    async with session_factory() as s:
        admin_one = await new_user(s, "ad1@b.vn", UserRole.ADMIN)
        admin_two = await new_user(s, "ad2@b.vn", UserRole.ADMIN)

        # Có 2 admin đang hoạt động: khóa admin_two được phép.
        await admin.set_user_active(s, actor=admin_one, user_id=admin_two.id, is_active=False)
        await s.commit()

        # admin_one lúc này là admin hoạt động cuối cùng: không được phép xóa hoặc khóa.
        with pytest.raises(ConflictError) as exc:
            await deletion.ensure_not_last_active_admin(s, user_id=admin_one.id)
        assert exc.value.code == "LAST_ADMIN_REQUIRED"

        with pytest.raises(ConflictError) as self_del_exc:
            await deletion.delete_account(
                s, storage, settings, user=admin_one, password="mat-khau-du-dai", ip="10.0.0.2"
            )
        assert self_del_exc.value.code == "LAST_ADMIN_REQUIRED"

        # Mở khóa lại admin_two -> có thể xóa admin_two.
        await admin.set_user_active(s, actor=admin_one, user_id=admin_two.id, is_active=True)
        await s.commit()
        await admin.delete_user(s, storage, actor=admin_one, user_id=admin_two.id)
        remaining = [row.email for row in await admin.list_users(s)]
        assert remaining == ["ad1@b.vn"]


async def test_admin_delete_user_purges_all_user_data_and_keeps_used_invite_audit(
    session_factory: SessionFactory, clean_db: None, settings: Settings
) -> None:
    storage = LocalStorage(settings.storage_dir)
    async with session_factory() as s:
        actor = await new_user(s, "ad@b.vn", UserRole.ADMIN)
        target = await new_user(s, "u@b.vn")
        doc, run_id = await documents.create_file_document(
            s, storage, settings, user=target, filename="bai.pdf", data=PDF_BYTES
        )
        s.add(
            LLMCall(
                run_id=run_id,
                task="W5",
                provider="p",
                model="m",
                prompt_version="v",
                input_tokens=1,
                output_tokens=1,
                latency_ms=1,
                cache_key="k",
                cache_namespace=f"doc:{doc.id}",
            )
        )
        await seed_sample(s, settings, user_id=target.id)
        await s.commit()
        cv_id = (await s.execute(select(ClaimVerification.id))).scalars().first()
        assert cv_id is not None
        await feedback.save_feedback(
            s, user=target, claim_verification_id=cv_id, verdict=FeedbackVerdict.AGREE, comment=None
        )
        await auth.create_invite(s, created_by=target.id)
        used_code = await auth.create_invite(s, created_by=target.id)
        await auth.register_with_invite(
            s, code=used_code, email="guest@b.vn", password="mat-khau-du-dai", display_name="G"
        )
        await auth.create_session(s, settings, user_id=target.id)
        await s.commit()

        await admin.delete_user(s, storage, actor=actor, user_id=target.id)

        assert await s.get(User, target.id) is None
        for model in (Document, VerificationRun, Feedback, WebSession):
            assert int(await s.scalar(select(func.count()).select_from(model)) or 0) == 0
        invites = list((await s.execute(select(Invite))).scalars())
        assert len(invites) == 1
        assert invites[0].used_at is not None and invites[0].created_by is None
        call = (await s.execute(select(LLMCall))).scalar_one()
        assert call.cache_key is None and call.run_id is None
    assert await storage.list_children(f"documents/{target.id}") == []


async def test_moderation_missing_or_deleted_user_not_found(
    session_factory: SessionFactory, clean_db: None, settings: Settings
) -> None:
    storage = LocalStorage(settings.storage_dir)
    async with session_factory() as s:
        actor = await new_user(s, "ad@b.vn", UserRole.ADMIN)
        gone = await new_user(s, "gone@b.vn")
        await s.execute(update(User).where(User.id == gone.id).values(deleted_at=datetime.now(UTC)))
        await s.commit()

        for uid in (uuid.uuid4(), gone.id):
            with pytest.raises(NotFoundError):
                await admin.set_user_active(s, actor=actor, user_id=uid, is_active=False)
            with pytest.raises(NotFoundError):
                await admin.set_user_active(s, actor=actor, user_id=uid, is_active=True)
            with pytest.raises(NotFoundError):
                await admin.delete_user(s, storage, actor=actor, user_id=uid)
