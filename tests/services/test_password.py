"""Đổi mật khẩu và đặt lại mật khẩu qua email (chức năng #5)."""

import re
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from citeproof.core.errors import AuthError, InputError, RateLimitedError
from citeproof.core.settings import Settings
from citeproof.db.models import LoginAttempt, PasswordResetToken, User, WebSession
from citeproof.services import auth, password
from tests.services.helpers import new_user

SessionFactory = async_sessionmaker[AsyncSession]
pytestmark = pytest.mark.db
OLD = "mat-khau-du-dai"
NEW = "mat-khau-moi-rat-dai"
_TOKEN_RE = re.compile(r"/password/reset\?token=([A-Za-z0-9_-]+)")


def _token(text: str) -> str:
    match = _TOKEN_RE.search(text)
    assert match, text
    return match.group(1)


def _settings(settings: Settings) -> Settings:
    return settings.model_copy(update={"public_base_url": "https://citeproof.example.org"})


async def test_request_reset_stores_hash_only_and_builds_public_link(
    session_factory: SessionFactory, clean_db: None, settings: Settings
) -> None:
    async with session_factory() as s:
        await new_user(s)
        message = await password.request_reset(s, _settings(settings), email=" U@B.vn ")
        await s.commit()
        assert message is not None
        token = _token(message.text)
        stored = (await s.execute(select(PasswordResetToken))).scalar_one()
    assert message.to == "u@b.vn"
    assert "https://citeproof.example.org/password/reset?token=" in message.text
    assert stored.token_hash != token and stored.token_hash == auth._sha256(token)
    assert stored.used_at is None


async def test_request_reset_unknown_or_deleted_email_returns_none(
    session_factory: SessionFactory, clean_db: None, settings: Settings
) -> None:
    async with session_factory() as s:
        user = await new_user(s)
        assert await password.request_reset(s, settings, email="khong@b.vn") is None
        await s.execute(update(User).where(User.id == user.id).values(deleted_at=func.now()))
        assert await password.request_reset(s, settings, email="u@b.vn") is None
        assert (await s.execute(select(PasswordResetToken))).first() is None


async def test_new_request_invalidates_previous_token(
    session_factory: SessionFactory, clean_db: None, settings: Settings
) -> None:
    async with session_factory() as s:
        await new_user(s)
        first = await password.request_reset(s, settings, email="u@b.vn")
        second = await password.request_reset(s, settings, email="u@b.vn")
        await s.commit()
        assert first is not None and second is not None
        with pytest.raises(InputError) as exc:
            await password.check_reset_token(s, _token(first.text))
        assert exc.value.code == "RESET_TOKEN_INVALID"
        user = await password.check_reset_token(s, _token(second.text))
    assert user.email == "u@b.vn"


async def test_request_reset_rate_limited_per_hour(
    session_factory: SessionFactory, clean_db: None, settings: Settings
) -> None:
    async with session_factory() as s:
        await new_user(s)
        sent = [await password.request_reset(s, settings, email="u@b.vn") for _ in range(4)]
        await s.commit()
        count = await s.scalar(select(func.count()).select_from(PasswordResetToken))
    assert [m is not None for m in sent] == [True, True, True, False]
    assert count == 3


async def test_expired_token_invalid(
    session_factory: SessionFactory, clean_db: None, settings: Settings
) -> None:
    async with session_factory() as s:
        await new_user(s)
        message = await password.request_reset(s, settings, email="u@b.vn")
        assert message is not None
        await s.execute(
            update(PasswordResetToken).values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
        await s.commit()
        with pytest.raises(InputError) as exc:
            await password.check_reset_token(s, _token(message.text))
    assert exc.value.code == "RESET_TOKEN_INVALID"


async def test_unknown_token_invalid(session_factory: SessionFactory, clean_db: None) -> None:
    async with session_factory() as s:
        with pytest.raises(InputError):
            await password.check_reset_token(s, "khong-ton-tai")


async def test_reset_password_marks_used_and_kills_sessions(
    session_factory: SessionFactory, clean_db: None, settings: Settings
) -> None:
    async with session_factory() as s:
        user = await new_user(s)
        await auth.create_session(s, settings, user_id=user.id)
        message = await password.request_reset(s, settings, email="u@b.vn")
        await s.commit()
        assert message is not None
        token = _token(message.text)
        await password.reset_password(s, token=token, new_password=NEW)
        await s.commit()
        await s.refresh(user)
        assert auth.verify_password(user.password_hash, NEW)
        assert (await s.execute(select(WebSession))).first() is None
        with pytest.raises(InputError):
            await password.reset_password(s, token=token, new_password="mat-khau-khac-nua")


async def test_reset_password_too_short_keeps_token(
    session_factory: SessionFactory, clean_db: None, settings: Settings
) -> None:
    async with session_factory() as s:
        await new_user(s)
        message = await password.request_reset(s, settings, email="u@b.vn")
        await s.commit()
        assert message is not None
        with pytest.raises(InputError) as exc:
            await password.reset_password(s, token=_token(message.text), new_password="ngan")
        assert exc.value.code == "PASSWORD_TOO_SHORT"
        await s.rollback()
        await password.check_reset_token(s, _token(message.text))


async def test_change_password_wrong_current_records_failure(
    session_factory: SessionFactory, clean_db: None, settings: Settings
) -> None:
    async with session_factory() as s:
        user = await new_user(s)
        token = await auth.create_session(s, settings, user_id=user.id)
        with pytest.raises(AuthError) as exc:
            await password.change_password(
                s,
                settings,
                user=user,
                current_password="sai-mat-khau-roi",
                new_password=NEW,
                keep_token=token,
                ip="10.0.0.1",
            )
        await s.commit()
        failures = await s.scalar(
            select(func.count()).select_from(LoginAttempt).where(LoginAttempt.succeeded.is_(False))
        )
    assert exc.value.code == "WRONG_PASSWORD"
    assert failures == 1


async def test_change_password_rate_limited(
    session_factory: SessionFactory, clean_db: None, settings: Settings
) -> None:
    limited = settings.model_copy(update={"login_max_failures_per_email": 1})
    async with session_factory() as s:
        user = await new_user(s)
        token = await auth.create_session(s, settings, user_id=user.id)
        kwargs = {"user": user, "new_password": NEW, "keep_token": token, "ip": "10.0.0.1"}
        with pytest.raises(AuthError):
            await password.change_password(s, limited, current_password="sai-1-mat-khau", **kwargs)
        with pytest.raises(RateLimitedError):
            await password.change_password(s, limited, current_password=OLD, **kwargs)


async def test_change_password_keeps_current_session_only(
    session_factory: SessionFactory, clean_db: None, settings: Settings
) -> None:
    async with session_factory() as s:
        user = await new_user(s)
        keep = await auth.create_session(s, settings, user_id=user.id)
        await auth.create_session(s, settings, user_id=user.id)
        pending = await password.request_reset(s, settings, email="u@b.vn")
        await password.change_password(
            s,
            settings,
            user=user,
            current_password=OLD,
            new_password=NEW,
            keep_token=keep,
            ip="10.0.0.1",
        )
        await s.commit()
        sessions = (await s.execute(select(WebSession.token_hash))).scalars().all()
        await s.refresh(user)
        assert auth.verify_password(user.password_hash, NEW)
        assert sessions == [auth._sha256(keep)]
        assert pending is not None
        with pytest.raises(InputError):
            await password.check_reset_token(s, _token(pending.text))


async def test_change_password_too_short(
    session_factory: SessionFactory, clean_db: None, settings: Settings
) -> None:
    async with session_factory() as s:
        user = await new_user(s)
        keep = await auth.create_session(s, settings, user_id=user.id)
        with pytest.raises(InputError) as exc:
            await password.change_password(
                s,
                settings,
                user=user,
                current_password=OLD,
                new_password="ngan",
                keep_token=keep,
                ip="10.0.0.1",
            )
    assert exc.value.code == "PASSWORD_TOO_SHORT"


async def test_concurrent_requests_respect_hourly_cap(
    session_factory: SessionFactory, clean_db: None, settings: Settings
) -> None:
    import asyncio

    async with session_factory() as s:
        await new_user(s)

    async def one() -> bool:
        async with session_factory() as s:
            message = await password.request_reset(s, settings, email="u@b.vn")
            await s.commit()
            return message is not None

    sent = await asyncio.gather(*(one() for _ in range(8)))
    async with session_factory() as s:
        count = await s.scalar(select(func.count()).select_from(PasswordResetToken))
    assert sum(sent) == 3
    assert count == 3


async def test_reset_and_change_password_revoke_api_tokens(
    session_factory: SessionFactory, clean_db: None, settings: Settings
) -> None:
    from citeproof.services import api_tokens

    async with session_factory() as s:
        user = await new_user(s)
        _, first = await api_tokens.create_token(s, user=user, name="a", expires_in_days=None)
        message = await password.request_reset(s, settings, email="u@b.vn")
        await s.commit()
        assert message is not None
        await password.reset_password(s, token=_token(message.text), new_password=NEW)
        await s.commit()
        assert await api_tokens.authenticate_token(s, first) is None

        _, second = await api_tokens.create_token(s, user=user, name="b", expires_in_days=None)
        keep = await auth.create_session(s, settings, user_id=user.id)
        await password.change_password(
            s,
            settings,
            user=user,
            current_password=NEW,
            new_password="mat-khau-thu-ba-dai",
            keep_token=keep,
            ip="10.0.0.1",
        )
        await s.commit()
        assert await api_tokens.authenticate_token(s, second) is None
