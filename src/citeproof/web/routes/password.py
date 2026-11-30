"""Quên mật khẩu và đặt lại mật khẩu qua email (chức năng #5).

Chỉ có khi `mail_backend` khác `none` (ngược lại 404). Trả lời `POST /password/forgot` giống hệt
nhau dù email có tài khoản hay không: mọi việc (tra tài khoản, tạo token, gửi thư) chạy sau khi
trả lời (`BackgroundTasks`, phiên DB riêng), nên thời gian phản hồi cũng không lộ điều đó.
Trang dùng token CSRF của phiên khi đã đăng nhập; cookie phiên đã hết hiệu lực bị xóa để
người dùng vẫn hoàn tất được việc đặt lại. Trang có token trả `Cache-Control: no-store`; log truy
cập của uvicorn đã tắt nên token trong URL không bị ghi lại.
"""

import logging
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Form, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from citeproof.core.errors import InputError, NotFoundError
from citeproof.core.settings import Settings
from citeproof.integrations.mail import Mailer, make_mailer
from citeproof.services import password
from citeproof.web.deps import SESSION_COOKIE, AppSettings, Csrf, CurrentUser, Db, MaybeUser
from citeproof.web.rendering import render

logger = logging.getLogger(__name__)
router = APIRouter()
_NO_STORE = {"Cache-Control": "no-store"}
MISMATCH = "Hai mật khẩu không khớp."


def _mailer(settings: Settings) -> Mailer:
    mailer = make_mailer(settings)
    if mailer is None:
        raise NotFoundError()
    return mailer


def _clear_stale_session(request: Request, current: CurrentUser | None, response: Response) -> None:
    """Cookie phiên không còn hợp lệ: xóa đi, nếu không POST sau đó sẽ bị đưa về trang đăng nhập."""
    if current is None and request.cookies.get(SESSION_COOKIE):
        response.delete_cookie(SESSION_COOKIE, path="/")


def _reset_page(
    request: Request,
    current: CurrentUser | None,
    *,
    token: str | None,
    error: str | None = None,
    status: int = 200,
) -> Response:
    response = render(
        request,
        "pages/password_reset.html",
        {"token": token, "error": error, "hide_nav": True},
        current=current,
        status=status,
        headers=_NO_STORE,
    )
    _clear_stale_session(request, current, response)
    return response


async def send_reset_mail(
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    mailer: Mailer,
    email: str,
) -> None:
    """Việc của `POST /password/forgot`, chạy sau khi đã trả lời; lỗi chỉ ghi log loại lỗi."""
    try:
        async with session_factory() as session:
            message = await password.request_reset(session, settings, email=email)
            await session.commit()
        if message is not None:
            await mailer.send(message)
    except Exception as exc:
        logger.warning("password_reset_request_failed", extra={"error_type": type(exc).__name__})


@router.get("/password/forgot")
async def forgot_page(request: Request, settings: AppSettings, current: MaybeUser) -> Response:
    _mailer(settings)
    response = render(
        request,
        "pages/password_forgot.html",
        {"sent": False, "hide_nav": True},
        current=current,
    )
    _clear_stale_session(request, current, response)
    return response


@router.post("/password/forgot", dependencies=[Csrf])
async def forgot_submit(
    request: Request,
    settings: AppSettings,
    current: MaybeUser,
    background: BackgroundTasks,
    email: Annotated[str, Form()] = "",
) -> Response:
    mailer = _mailer(settings)
    background.add_task(send_reset_mail, request.app.state.session_factory, settings, mailer, email)
    return render(
        request, "pages/password_forgot.html", {"sent": True, "hide_nav": True}, current=current
    )


@router.get("/password/reset")
async def reset_page(
    request: Request, db: Db, settings: AppSettings, current: MaybeUser, token: str = ""
) -> Response:
    _mailer(settings)
    try:
        await password.check_reset_token(db, token)
    except InputError as exc:
        return _reset_page(request, current, token=None, error=str(exc), status=400)
    return _reset_page(request, current, token=token)


@router.post("/password/reset", dependencies=[Csrf])
async def reset_submit(
    request: Request,
    db: Db,
    settings: AppSettings,
    current: MaybeUser,
    token: Annotated[str, Form()] = "",
    password_value: Annotated[str, Form(alias="password")] = "",
    password_confirm: Annotated[str, Form()] = "",
) -> Response:
    _mailer(settings)
    try:
        await password.check_reset_token(db, token)
    except InputError as exc:
        return _reset_page(request, current, token=None, error=str(exc), status=400)
    if password_value != password_confirm:
        return _reset_page(request, current, token=token, error=MISMATCH, status=400)
    try:
        await password.reset_password(db, token=token, new_password=password_value)
    except InputError as exc:
        await db.rollback()
        keep = token if exc.code == "PASSWORD_TOO_SHORT" else None
        return _reset_page(request, current, token=keep, error=str(exc), status=400)
    await db.commit()
    return RedirectResponse("/login?reset=1", status_code=303)
