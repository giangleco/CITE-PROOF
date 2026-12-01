"""`/api/v1/me`: tài khoản hiện tại và đồng ý dữ liệu."""

from typing import Any

from fastapi import APIRouter

from citeproof.api.deps import ApiUser
from citeproof.services import auth
from citeproof.web.deps import AppSettings, Db

router = APIRouter(tags=["me"])


def _me(principal: ApiUser, settings: AppSettings) -> dict[str, Any]:
    user = principal.user
    return {
        "id": str(user.id),
        "email": user.email,
        "display_name": user.display_name,
        "role": user.role,
        "consent_required": auth.needs_consent(user, settings),
        "consent_at": user.consent_llm_at.isoformat() if user.consent_llm_at else None,
    }


@router.get("/me")
async def get_me(principal: ApiUser, settings: AppSettings) -> dict[str, Any]:
    return _me(principal, settings)


@router.post("/me/consent")
async def post_consent(principal: ApiUser, db: Db, settings: AppSettings) -> dict[str, Any]:
    """Ghi nhận đồng ý điều khoản dữ liệu (nội dung như màn hình `/consent`, FR-63)."""
    await auth.record_consent(db, principal.user, settings)
    await db.commit()
    return _me(principal, settings)
