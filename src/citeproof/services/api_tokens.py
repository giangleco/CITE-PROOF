"""Token API cá nhân cho REST API (chức năng #10).

Token `cp_<token_urlsafe(32)>` chỉ hiện một lần lúc tạo; DB lưu SHA-256 và 8 ký tự đầu để nhận
diện. Tối đa `MAX_ACTIVE_TOKENS` token còn hiệu lực mỗi người. Token hết hạn, đã thu hồi hoặc của
tài khoản đã xóa không xác thực được. Không log token.
"""

import hashlib
import secrets
import unicodedata
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from citeproof.core.errors import InputError, NotFoundError
from citeproof.db.models import ApiToken, User

TOKEN_PREFIX = "cp_"
MAX_ACTIVE_TOKENS = 10
MAX_NAME = 100
# Ghi `last_used_at` tối đa mỗi phút một lần (tránh ghi DB ở mọi request).
_TOUCH_EVERY = timedelta(minutes=1)


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _now() -> datetime:
    return datetime.now(UTC)


def _active(now: datetime) -> tuple[object, ...]:
    return (
        ApiToken.revoked_at.is_(None),
        or_(ApiToken.expires_at.is_(None), ApiToken.expires_at > now),
    )


async def create_token(
    session: AsyncSession, *, user: User, name: str, expires_in_days: int | None
) -> tuple[ApiToken, str]:
    clean = unicodedata.normalize("NFC", name).strip()[:MAX_NAME]
    if not clean:
        raise InputError("Hãy đặt tên cho token.", code="TOKEN_NAME_REQUIRED")
    now = _now()
    active = await session.scalar(
        select(func.count()).select_from(ApiToken).where(ApiToken.user_id == user.id, *_active(now))  # type: ignore[arg-type]
    )
    if int(active or 0) >= MAX_ACTIVE_TOKENS:
        raise InputError(
            f"Bạn đã có {MAX_ACTIVE_TOKENS} token còn hiệu lực; thu hồi bớt trước khi tạo mới.",
            code="TOKEN_LIMIT",
        )
    plain = TOKEN_PREFIX + secrets.token_urlsafe(32)
    token = ApiToken(
        user_id=user.id,
        name=clean,
        token_hash=_sha256(plain),
        token_prefix=plain[len(TOKEN_PREFIX) : len(TOKEN_PREFIX) + 8],
        expires_at=None if expires_in_days is None else now + timedelta(days=expires_in_days),
    )
    session.add(token)
    await session.flush()
    return token, plain


async def list_tokens(session: AsyncSession, *, user: User) -> list[ApiToken]:
    """Token chưa thu hồi của người dùng (kể cả đã hết hạn), mới nhất trước."""
    rows = await session.execute(
        select(ApiToken)
        .where(ApiToken.user_id == user.id, ApiToken.revoked_at.is_(None))
        .order_by(ApiToken.created_at.desc(), ApiToken.id)
    )
    return list(rows.scalars())


async def revoke_token(session: AsyncSession, *, user: User, token_id: UUID) -> None:
    token = await session.scalar(
        select(ApiToken).where(ApiToken.id == token_id, ApiToken.user_id == user.id)
    )
    if token is None:
        raise NotFoundError()
    if token.revoked_at is None:
        token.revoked_at = _now()
        await session.flush()


async def authenticate_token(session: AsyncSession, plain: str) -> User | None:
    """Người dùng của token còn hiệu lực; None nếu không có, hết hạn, thu hồi, tài khoản đã xóa."""
    if not plain.startswith(TOKEN_PREFIX):
        return None
    now = _now()
    row = (
        await session.execute(
            select(ApiToken, User)
            .join(User, User.id == ApiToken.user_id)
            .where(
                ApiToken.token_hash == _sha256(plain),
                User.deleted_at.is_(None),
                User.is_active.is_(True),
                *_active(now),  # type: ignore[arg-type]
            )
        )
    ).one_or_none()
    if row is None:
        return None
    token, user = row
    if token.last_used_at is None or token.last_used_at < now - _TOUCH_EVERY:
        token.last_used_at = now
        await session.flush()
    return user
