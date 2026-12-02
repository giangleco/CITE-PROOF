"""Trang tài khoản, đổi mật khẩu (chức năng #5) và xóa tài khoản (FR-62)."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Form, Request
from fastapi.responses import RedirectResponse, Response

from citeproof.core.errors import AuthError, ConflictError, InputError, RateLimitedError
from citeproof.services import api_tokens, deletion, password
from citeproof.web.deps import (
    SESSION_COOKIE,
    AppSettings,
    AppStorage,
    Csrf,
    Db,
    UserDep,
    rollback_keeping_user,
)
from citeproof.web.rendering import render

router = APIRouter()


TOKEN_DAYS = {"30": 30, "90": 90, "365": 365, "0": None}


async def _account(
    request: Request,
    db: Db,
    current: UserDep,
    *,
    status: int = 200,
    extra: dict[str, object] | None = None,
    headers: dict[str, str] | None = None,
) -> Response:
    context: dict[str, object] = {
        "password_changed": request.query_params.get("password") == "changed",
        "tokens": await api_tokens.list_tokens(db, user=current.user),
        **(extra or {}),
    }
    return render(
        request, "pages/account.html", context, current=current, status=status, headers=headers
    )


@router.get("/account")
async def account_page(request: Request, db: Db, current: UserDep) -> Response:
    return await _account(request, db, current)


@router.post("/account/tokens", dependencies=[Csrf])
async def create_api_token(
    request: Request,
    db: Db,
    current: UserDep,
    name: Annotated[str, Form()] = "",
    days: Annotated[str, Form()] = "90",
) -> Response:
    """Token mới chỉ hiện một lần trong trang trả về (không redirect, không cache)."""
    if days not in TOKEN_DAYS:
        return await _account(
            request, db, current, status=400, extra={"token_error": "Thời hạn không hợp lệ."}
        )
    try:
        _, plain = await api_tokens.create_token(
            db, user=current.user, name=name, expires_in_days=TOKEN_DAYS[days]
        )
    except InputError as exc:
        await rollback_keeping_user(db, current)
        return await _account(request, db, current, status=400, extra={"token_error": str(exc)})
    await db.commit()
    return await _account(
        request, db, current, extra={"new_token": plain}, headers={"Cache-Control": "no-store"}
    )


@router.post("/account/tokens/{token_id}/revoke", dependencies=[Csrf])
async def revoke_api_token(db: Db, current: UserDep, token_id: UUID) -> Response:
    await api_tokens.revoke_token(db, user=current.user, token_id=token_id)
    await db.commit()
    return RedirectResponse("/account", status_code=303)


@router.post("/account/password", dependencies=[Csrf])
async def account_password(
    request: Request,
    db: Db,
    settings: AppSettings,
    current: UserDep,
    current_password: Annotated[str, Form()] = "",
    password_value: Annotated[str, Form(alias="password")] = "",
    password_confirm: Annotated[str, Form()] = "",
) -> Response:
    """Đổi mật khẩu; giữ phiên hiện tại, đăng xuất các thiết bị khác."""
    status = 400
    if password_value != password_confirm:
        message = "Hai mật khẩu không khớp."
    else:
        ip = request.client.host if request.client else "unknown"
        try:
            await password.change_password(
                db,
                settings,
                user=current.user,
                current_password=current_password,
                new_password=password_value,
                keep_token=current.token,
                ip=ip,
            )
        except (AuthError, RateLimitedError) as exc:
            await db.commit()  # ghi lại lần nhập sai cho giới hạn đăng nhập
            message = str(exc)
            status = 429 if isinstance(exc, RateLimitedError) else 400
        except InputError as exc:
            await rollback_keeping_user(db, current)
            message = str(exc)
        else:
            await db.commit()
            return RedirectResponse("/account?password=changed", status_code=303)
    return await _account(request, db, current, status=status, extra={"password_error": message})


@router.post("/account/delete", dependencies=[Csrf])
async def account_delete(
    request: Request,
    db: Db,
    storage: AppStorage,
    current: UserDep,
    settings: AppSettings,
    password: Annotated[str, Form()] = "",
) -> Response:
    ip = request.client.host if request.client else "unknown"
    try:
        await deletion.delete_account(
            db, storage, settings, user=current.user, password=password, ip=ip
        )
    except (AuthError, RateLimitedError) as exc:
        await db.commit()  # ghi lại lần nhập sai cho giới hạn đăng nhập
        status = 429 if isinstance(exc, RateLimitedError) else 400
        return await _account(request, db, current, status=status, extra={"error": str(exc)})
    except ConflictError as exc:
        await rollback_keeping_user(db, current)
        return await _account(request, db, current, status=409, extra={"error": str(exc)})
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(SESSION_COOKIE, path="/")
    return response
