"""Trang tài khoản, đổi mật khẩu (chức năng #5) và xóa tài khoản (FR-62)."""

from typing import Annotated

from fastapi import APIRouter, Form, Request
from fastapi.responses import RedirectResponse, Response

from citeproof.core.errors import AuthError, InputError, RateLimitedError
from citeproof.services import deletion, password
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


@router.get("/account")
async def account_page(request: Request, current: UserDep) -> Response:
    changed = request.query_params.get("password") == "changed"
    return render(request, "pages/account.html", {"password_changed": changed}, current=current)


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
    return render(
        request, "pages/account.html", {"password_error": message}, current=current, status=status
    )


@router.post("/account/delete", dependencies=[Csrf])
async def account_delete(
    request: Request,
    db: Db,
    storage: AppStorage,
    current: UserDep,
    password: Annotated[str, Form()] = "",
) -> Response:
    try:
        await deletion.delete_account(db, storage, user=current.user, password=password)
    except AuthError as exc:
        return render(
            request, "pages/account.html", {"error": str(exc)}, current=current, status=400
        )
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(SESSION_COOKIE, path="/")
    return response
