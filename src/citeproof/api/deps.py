"""Xác thực REST API (chức năng #10, `09` §4.1).

- `Authorization: Bearer cp_…`: token cá nhân; không cần CSRF (không gửi kèm tự động).
- Không có Bearer: cookie phiên của giao diện web (frontend cùng domain); method thay đổi dữ
  liệu bắt buộc header `X-CSRF-Token` bằng token CSRF của phiên.
- Không có cả hai, hoặc token sai/hết hạn/thu hồi: 401 `UNAUTHENTICATED` (JSON, không redirect).
"""

import secrets
from dataclasses import dataclass
from typing import Annotated, Literal

from fastapi import Depends, Request

from citeproof.db.models import User
from citeproof.services import api_tokens, auth
from citeproof.web.deps import (
    CSRF_HEADER,
    SESSION_COOKIE,
    AppSettings,
    ConsentRequired,
    CsrfError,
    Db,
    LoginRequired,
)

_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


@dataclass(frozen=True)
class ApiPrincipal:
    user: User
    via: Literal["token", "session"]

    @property
    def is_admin(self) -> bool:
        return self.user.role == "admin"


async def api_user(request: Request, db: Db, settings: AppSettings) -> ApiPrincipal:
    header = request.headers.get("authorization", "")
    if header:
        scheme, _, credential = header.partition(" ")
        if scheme.lower() != "bearer" or not credential.strip():
            raise LoginRequired
        user = await api_tokens.authenticate_token(db, credential.strip())
        await db.commit()
        if user is None:
            raise LoginRequired
        return ApiPrincipal(user=user, via="token")
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        loaded = await auth.load_session(db, settings, token)
        await db.commit()
        if loaded is not None:
            user, web_session = loaded
            if request.method not in _SAFE_METHODS:
                given = request.headers.get(CSRF_HEADER, "")
                if not given or not secrets.compare_digest(given, web_session.csrf_token):
                    raise CsrfError
            return ApiPrincipal(user=user, via="session")
    raise LoginRequired


async def api_consented(
    principal: Annotated[ApiPrincipal, Depends(api_user)], settings: AppSettings
) -> ApiPrincipal:
    """Thao tác tạo việc cho LLM/nguồn ngoài cần đồng ý dữ liệu (FR-63): 403 `CONSENT_REQUIRED`."""
    if auth.needs_consent(principal.user, settings):
        raise ConsentRequired
    return principal


ApiUser = Annotated[ApiPrincipal, Depends(api_user)]
ApiConsentedUser = Annotated[ApiPrincipal, Depends(api_consented)]
