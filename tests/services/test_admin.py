"""Quản trị người dùng và mã mời trên web (chức năng #6)."""

from datetime import UTC, datetime

import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from citeproof.core.enums import UserRole
from citeproof.core.errors import ConflictError, InputError, NotFoundError
from citeproof.db.models import Invite, User
from citeproof.services import admin, auth
from tests.services.helpers import new_user

SessionFactory = async_sessionmaker[AsyncSession]
pytestmark = pytest.mark.db


async def _invite_id(s: AsyncSession, code: str) -> object:
    from sqlalchemy import select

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
    import uuid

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
