"""Quên mật khẩu và đặt lại mật khẩu qua email (chức năng #5).

Chỉ có khi `mail_backend` khác `none` (ngược lại 404). Trả lời `POST /password/forgot` giống hệt
nhau dù email có tài khoản hay không, và thư được gửi sau khi trả lời (`BackgroundTasks`) nên
thời gian phản hồi cũng không lộ điều đó. Trang có token trả `Cache-Control: no-store`; log truy
cập của uvicorn đã tắt nên token trong URL không bị ghi lại.
"""

from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Form, Request
from fastapi.responses import RedirectResponse, Response

from citeproof.core.errors import InputError, NotFoundError
from citeproof.core.settings import Settings
from citeproof.integrations.mail import Mailer, make_mailer
from citeproof.services import password
from citeproof.web.deps import AppSettings, Csrf, Db
from citeproof.web.rendering import render

router = APIRouter()
_NO_STORE = {"Cache-Control": "no-store"}
MISMATCH = "Hai mật khẩu không khớp."


def _mailer(settings: Settings) -> Mailer:
    mailer = make_mailer(settings)
    if mailer is None:
        raise NotFoundError()
    return mailer


def _reset_page(
    request: Request,
    *,
    token: str | None,
    error: str | None = None,
    status: int = 200,
) -> Response:
    return render(
        request,
        "pages/password_reset.html",
        {"token": token, "error": error, "hide_nav": True},
        status=status,
        headers=_NO_STORE,
    )


@router.get("/password/forgot")
async def forgot_page(request: Request, settings: AppSettings) -> Response:
    _mailer(settings)
    return render(request, "pages/password_forgot.html", {"sent": False, "hide_nav": True})


@router.post("/password/forgot", dependencies=[Csrf])
async def forgot_submit(
    request: Request,
    db: Db,
    settings: AppSettings,
    background: BackgroundTasks,
    email: Annotated[str, Form()] = "",
) -> Response:
    mailer = _mailer(settings)
    message = await password.request_reset(db, settings, email=email)
    await db.commit()
    if message is not None:
        background.add_task(mailer.send, message)
    return render(request, "pages/password_forgot.html", {"sent": True, "hide_nav": True})


@router.get("/password/reset")
async def reset_page(request: Request, db: Db, settings: AppSettings, token: str = "") -> Response:
    _mailer(settings)
    try:
        await password.check_reset_token(db, token)
    except InputError as exc:
        return _reset_page(request, token=None, error=str(exc), status=400)
    return _reset_page(request, token=token)


@router.post("/password/reset", dependencies=[Csrf])
async def reset_submit(
    request: Request,
    db: Db,
    settings: AppSettings,
    token: Annotated[str, Form()] = "",
    password_value: Annotated[str, Form(alias="password")] = "",
    password_confirm: Annotated[str, Form()] = "",
) -> Response:
    _mailer(settings)
    try:
        await password.check_reset_token(db, token)
    except InputError as exc:
        return _reset_page(request, token=None, error=str(exc), status=400)
    if password_value != password_confirm:
        return _reset_page(request, token=token, error=MISMATCH, status=400)
    try:
        await password.reset_password(db, token=token, new_password=password_value)
    except InputError as exc:
        await db.rollback()
        keep = token if exc.code == "PASSWORD_TOO_SHORT" else None
        return _reset_page(request, token=keep, error=str(exc), status=400)
    await db.commit()
    return RedirectResponse("/login?reset=1", status_code=303)
