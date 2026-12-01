"""Token API cá nhân (Authorization: Bearer cp_…), chức năng #10."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from citeproof.core.errors import InputError, NotFoundError
from citeproof.db.models import ApiToken, User
from citeproof.services import api_tokens, auth
from tests.services.helpers import new_user

SessionFactory = async_sessionmaker[AsyncSession]
pytestmark = pytest.mark.db


async def test_create_token_stores_hash_and_prefix(
    session_factory: SessionFactory, clean_db: None
) -> None:
    async with session_factory() as s:
        user = await new_user(s)
        token, plain = await api_tokens.create_token(
            s, user=user, name="  Zotero  ", expires_in_days=30
        )
        await s.commit()
        stored = (await s.execute(select(ApiToken))).scalar_one()
    assert plain.startswith("cp_") and len(plain) > 40
    assert stored.token_hash == auth._sha256(plain) and stored.token_hash != plain
    assert stored.token_prefix == plain[3:11]
    assert stored.name == "Zotero"
    assert stored.expires_at is not None
    assert token.id == stored.id


async def test_authenticate_valid_revoked_expired_and_deleted(
    session_factory: SessionFactory, clean_db: None
) -> None:
    async with session_factory() as s:
        user = await new_user(s)
        token, plain = await api_tokens.create_token(s, user=user, name="cli", expires_in_days=None)
        await s.commit()
        found = await api_tokens.authenticate_token(s, plain)
        assert found is not None and found.id == user.id
        assert await api_tokens.authenticate_token(s, plain + "x") is None
        assert await api_tokens.authenticate_token(s, "khong-phai-token") is None
        await s.execute(
            update(ApiToken).values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
        await s.commit()
        assert await api_tokens.authenticate_token(s, plain) is None
        await s.execute(update(ApiToken).values(expires_at=None))
        await api_tokens.revoke_token(s, user=user, token_id=token.id)
        await s.commit()
        assert await api_tokens.authenticate_token(s, plain) is None


async def test_deleted_user_token_rejected(session_factory: SessionFactory, clean_db: None) -> None:
    async with session_factory() as s:
        user = await new_user(s)
        _, plain = await api_tokens.create_token(s, user=user, name="cli", expires_in_days=None)
        await s.execute(update(User).where(User.id == user.id).values(deleted_at=datetime.now(UTC)))
        await s.commit()
        assert await api_tokens.authenticate_token(s, plain) is None


async def test_token_limit_and_name_rules(session_factory: SessionFactory, clean_db: None) -> None:
    async with session_factory() as s:
        user = await new_user(s)
        with pytest.raises(InputError):
            await api_tokens.create_token(s, user=user, name="   ", expires_in_days=None)
        for index in range(api_tokens.MAX_ACTIVE_TOKENS):
            await api_tokens.create_token(s, user=user, name=f"t{index}", expires_in_days=None)
        with pytest.raises(InputError) as exc:
            await api_tokens.create_token(s, user=user, name="one more", expires_in_days=None)
    assert exc.value.code == "TOKEN_LIMIT"


async def test_revoke_other_users_token_not_found(
    session_factory: SessionFactory, clean_db: None
) -> None:
    async with session_factory() as s:
        owner = await new_user(s)
        other = await new_user(s, "o@b.vn")
        token, _ = await api_tokens.create_token(s, user=owner, name="cli", expires_in_days=None)
        with pytest.raises(NotFoundError):
            await api_tokens.revoke_token(s, user=other, token_id=token.id)
        listed = await api_tokens.list_tokens(s, user=owner)
    assert [t.name for t in listed] == ["cli"]
