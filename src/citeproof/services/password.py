"""Đổi mật khẩu khi đã đăng nhập và đặt lại mật khẩu qua email (chức năng #5).

Token đặt lại: `secrets.token_urlsafe(32)`, DB chỉ lưu SHA-256, dùng một lần, hết hạn sau
`password_reset_ttl_minutes`; yêu cầu mới vô hiệu token cũ; tối đa
`password_reset_max_per_hour` yêu cầu mỗi tài khoản mỗi giờ. Link dựng từ
`Settings.public_url()`, không bao giờ từ header của request. Đổi hoặc đặt lại mật khẩu xóa
phiên đăng nhập khác (đặt lại: mọi phiên) và thu hồi mọi token API. Không hàm nào log email,
token hay mật khẩu.
"""

import hashlib
import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from citeproof.core.errors import AuthError, InputError
from citeproof.core.settings import Settings
from citeproof.db.models import ApiToken, PasswordResetToken, User, WebSession
from citeproof.integrations.mail import MailMessage
from citeproof.services import auth

RESET_PATH = "/password/reset"
_INVALID = "Liên kết đặt lại mật khẩu không hợp lệ hoặc đã hết hạn."


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _now() -> datetime:
    return datetime.now(UTC)


def _check_new_password(new_password: str) -> None:
    if len(new_password) < auth.MIN_PASSWORD_LENGTH:
        raise InputError(
            f"Mật khẩu cần ít nhất {auth.MIN_PASSWORD_LENGTH} ký tự.", code="PASSWORD_TOO_SHORT"
        )


async def _revoke_api_tokens(session: AsyncSession, user_id: object) -> None:
    """Đổi/đặt lại mật khẩu thu hồi mọi token API: token tạo bằng phiên bị lộ cũng mất hiệu lực."""
    await session.execute(
        update(ApiToken)
        .where(ApiToken.user_id == user_id, ApiToken.revoked_at.is_(None))
        .values(revoked_at=func.now())
        .execution_options(synchronize_session=False)
    )


async def _invalidate_pending(session: AsyncSession, user_id: object) -> None:
    await session.execute(
        update(PasswordResetToken)
        .where(PasswordResetToken.user_id == user_id, PasswordResetToken.used_at.is_(None))
        .values(used_at=func.now())
        .execution_options(synchronize_session=False)
    )


async def change_password(
    session: AsyncSession,
    settings: Settings,
    *,
    user: User,
    current_password: str,
    new_password: str,
    keep_token: str,
    ip: str,
) -> None:
    """Đổi mật khẩu; mật khẩu hiện tại sai được tính như một lần đăng nhập sai.

    Caller commit cả khi lỗi `AuthError` để lần sai được ghi lại (giới hạn đăng nhập).
    """
    _check_new_password(new_password)
    try:
        await auth.authenticate(
            session, settings, email=user.email, password=current_password, ip=ip
        )
    except AuthError:
        raise AuthError("Mật khẩu hiện tại không đúng.", code="WRONG_PASSWORD") from None
    user.password_hash = auth.hash_password(new_password)
    await session.execute(
        delete(WebSession).where(
            WebSession.user_id == user.id, WebSession.token_hash != _sha256(keep_token)
        )
    )
    await _invalidate_pending(session, user.id)
    await _revoke_api_tokens(session, user.id)
    await session.flush()


async def request_reset(
    session: AsyncSession, settings: Settings, *, email: str
) -> MailMessage | None:
    """Tạo token và thư đặt lại; None khi email không có tài khoản hoặc vượt hạn mức giờ.

    Caller trả cùng một câu trả lời trong mọi trường hợp (không lộ email nào có tài khoản).
    """
    email_norm = auth.normalize_email(email)
    # Khóa dòng người dùng: các yêu cầu đồng thời cho cùng tài khoản xếp hàng, nên phép đếm
    # hạn mức giờ bên dưới không bị vượt.
    user = (
        await session.execute(
            select(User)
            .where(User.email == email_norm, User.deleted_at.is_(None), User.is_active.is_(True))
            .with_for_update()
        )
    ).scalar_one_or_none()
    if user is None:
        return None
    recent = await session.scalar(
        select(func.count())
        .select_from(PasswordResetToken)
        .where(
            PasswordResetToken.user_id == user.id,
            PasswordResetToken.created_at > _now() - timedelta(hours=1),
        )
    )
    if int(recent or 0) >= settings.password_reset_max_per_hour:
        return None
    await _invalidate_pending(session, user.id)
    token = secrets.token_urlsafe(32)
    ttl = settings.password_reset_ttl_minutes
    session.add(
        PasswordResetToken(
            token_hash=_sha256(token),
            user_id=user.id,
            expires_at=_now() + timedelta(minutes=ttl),
        )
    )
    await session.flush()
    link = f"{settings.public_url()}{RESET_PATH}?token={token}"
    text = (
        f"Xin chào {user.display_name},\n\n"
        "Có người (có thể là bạn) vừa yêu cầu đặt lại mật khẩu CiteProof cho tài khoản này.\n"
        f"Mở liên kết sau trong {ttl} phút để đặt mật khẩu mới:\n\n{link}\n\n"
        "Nếu bạn không yêu cầu, hãy bỏ qua thư này; mật khẩu hiện tại vẫn giữ nguyên.\n"
    )
    return MailMessage(to=user.email, subject="Đặt lại mật khẩu CiteProof", text=text)


async def _valid_token_row(
    session: AsyncSession, token: str, *, lock: bool
) -> tuple[PasswordResetToken, User]:
    stmt = (
        select(PasswordResetToken, User)
        .join(User, User.id == PasswordResetToken.user_id)
        .where(PasswordResetToken.token_hash == _sha256(token.strip()))
    )
    if lock:
        stmt = stmt.with_for_update(of=PasswordResetToken)
    row = (await session.execute(stmt)).one_or_none()
    if row is None:
        raise InputError(_INVALID, code="RESET_TOKEN_INVALID")
    reset, user = row
    if (
        reset.used_at is not None
        or reset.expires_at <= _now()
        or user.deleted_at is not None
        or not user.is_active
    ):
        raise InputError(_INVALID, code="RESET_TOKEN_INVALID")
    return reset, user


async def check_reset_token(session: AsyncSession, token: str) -> User:
    """Người dùng của token còn hiệu lực (không dùng token); sai → `RESET_TOKEN_INVALID`."""
    _, user = await _valid_token_row(session, token, lock=False)
    return user


async def reset_password(session: AsyncSession, *, token: str, new_password: str) -> User:
    """Đặt mật khẩu mới bằng token (khóa dòng token), đánh dấu đã dùng, xóa mọi phiên."""
    reset, user = await _valid_token_row(session, token, lock=True)
    _check_new_password(new_password)
    user.password_hash = auth.hash_password(new_password)
    reset.used_at = _now()
    await _invalidate_pending(session, user.id)
    await _revoke_api_tokens(session, user.id)
    await session.execute(delete(WebSession).where(WebSession.user_id == user.id))
    await session.flush()
    return user
