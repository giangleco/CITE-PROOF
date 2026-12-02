"""Quản trị trên web cho admin: danh sách người dùng, mã mời, thu hồi mã (chức năng #6).

Tạo người dùng và mã mời dùng lại `services.auth` (cùng quy tắc với CLI). Mã mời chỉ lưu
SHA-256 nên danh sách không bao giờ có mã gốc.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from citeproof.core.errors import ConflictError, NotFoundError
from citeproof.db.models import Invite, PasswordResetToken, User, WebSession
from citeproof.services import deletion
from citeproof.storage import Storage

InviteStatus = Literal["active", "used", "expired"]
# Trang admin chỉ hiện chừng này mã mời gần nhất.
INVITE_LIST_LIMIT = 200
SELF_LOCK_MESSAGE = "Không thể tự khóa hoặc mở khóa tài khoản đang đăng nhập."
SELF_DELETE_MESSAGE = "Không thể tự xóa tài khoản đang đăng nhập."


@dataclass(frozen=True)
class UserRow:
    id: UUID
    email: str
    display_name: str
    role: str
    is_active: bool
    created_at: datetime
    consent_llm_at: datetime | None


@dataclass(frozen=True)
class InviteRow:
    id: UUID
    created_at: datetime
    expires_at: datetime | None
    used_at: datetime | None
    used_by_email: str | None
    created_by_email: str | None
    status: InviteStatus


def invite_status(
    used_at: datetime | None, expires_at: datetime | None, now: datetime
) -> InviteStatus:
    if used_at is not None:
        return "used"
    if expires_at is not None and expires_at <= now:
        return "expired"
    return "active"


async def list_users(session: AsyncSession) -> list[UserRow]:
    """Người dùng chưa xóa, mới nhất trước."""
    rows = await session.execute(
        select(User).where(User.deleted_at.is_(None)).order_by(User.created_at.desc(), User.email)
    )
    return [
        UserRow(
            id=user.id,
            email=user.email,
            display_name=user.display_name,
            role=user.role,
            is_active=user.is_active,
            created_at=user.created_at,
            consent_llm_at=user.consent_llm_at,
        )
        for user in rows.scalars()
    ]


async def list_invites(session: AsyncSession) -> list[InviteRow]:
    """Mã mời gần nhất (tối đa `INVITE_LIST_LIMIT`), kèm email người tạo và người đã dùng."""
    creator = aliased(User)
    user = aliased(User)
    rows = await session.execute(
        select(Invite, creator.email, user.email)
        .outerjoin(creator, creator.id == Invite.created_by)
        .outerjoin(user, user.id == Invite.used_by)
        .order_by(Invite.created_at.desc(), Invite.id)
        .limit(INVITE_LIST_LIMIT)
    )
    now = datetime.now(UTC)
    return [
        InviteRow(
            id=invite.id,
            created_at=invite.created_at,
            expires_at=invite.expires_at,
            used_at=invite.used_at,
            used_by_email=used_by_email,
            created_by_email=created_by_email,
            status=invite_status(invite.used_at, invite.expires_at, now),
        )
        for invite, created_by_email, used_by_email in rows.all()
    ]


async def revoke_invite(session: AsyncSession, invite_id: UUID) -> None:
    """Cho mã còn hiệu lực hết hạn ngay; mã đã dùng hoặc đã hết hạn → `ConflictError`."""
    invite = (
        await session.execute(select(Invite).where(Invite.id == invite_id).with_for_update())
    ).scalar_one_or_none()
    if invite is None:
        raise NotFoundError()
    now = datetime.now(UTC)
    if invite_status(invite.used_at, invite.expires_at, now) != "active":
        raise ConflictError("Mã mời này đã được dùng hoặc đã hết hạn.", code="INVITE_NOT_ACTIVE")
    invite.expires_at = now
    await session.flush()


async def set_user_active(
    session: AsyncSession, *, actor: User, user_id: UUID, is_active: bool
) -> User:
    """Khóa hoặc mở khóa tài khoản người dùng khác; khi khóa sẽ thu hồi ngay mọi phiên đăng nhập."""
    if actor.id == user_id:
        raise ConflictError(SELF_LOCK_MESSAGE, code="SELF_ACTION_FORBIDDEN")
    if is_active:
        target = (
            await session.execute(
                select(User).where(User.id == user_id, User.deleted_at.is_(None)).with_for_update()
            )
        ).scalar_one_or_none()
        if target is None:
            raise NotFoundError()
        target.is_active = True
    else:
        target = await deletion.ensure_not_last_active_admin(session, user_id=user_id)
        target.is_active = False
        await session.execute(delete(WebSession).where(WebSession.user_id == target.id))
        await session.execute(
            update(PasswordResetToken)
            .where(PasswordResetToken.user_id == target.id, PasswordResetToken.used_at.is_(None))
            .values(used_at=func.now())
            .execution_options(synchronize_session=False)
        )
    await session.flush()
    return target


async def delete_user(
    session: AsyncSession, storage: Storage, *, actor: User, user_id: UUID
) -> None:
    """Xóa vĩnh viễn người dùng khác cùng dữ liệu liên quan (dùng chung `deletion.purge_user`)."""
    if actor.id == user_id:
        raise ConflictError(SELF_DELETE_MESSAGE, code="SELF_ACTION_FORBIDDEN")
    target = await deletion.ensure_not_last_active_admin(session, user_id=user_id)
    await deletion.purge_user(session, storage, user=target)
