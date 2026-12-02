"""Trang quản trị cho admin: người dùng và mã mời (chức năng #6).

Người không phải admin nhận 404 (`require_admin`). Mã mời mới chỉ hiện một lần trong phản hồi
của POST (không redirect, `Cache-Control: no-store`), không bao giờ nằm trong URL hay log.
"""

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse, Response

from citeproof.core.enums import UserRole
from citeproof.core.errors import ConflictError, InputError
from citeproof.services import admin, auth
from citeproof.web.deps import (
    AppStorage,
    Csrf,
    CurrentUser,
    Db,
    require_admin,
    rollback_keeping_user,
)
from citeproof.web.rendering import render

router = APIRouter()
AdminUser = Annotated[CurrentUser, Depends(require_admin)]
INVITE_MIN_DAYS = 1
INVITE_MAX_DAYS = 90
INVITE_DEFAULT_DAYS = 14
_ROLES = {role.value: role for role in (UserRole.USER, UserRole.ADMIN)}
_NO_STORE = {"Cache-Control": "no-store"}
_DONE_MESSAGES = {
    "locked": "Đã khóa tài khoản.",
    "unlocked": "Đã mở khóa tài khoản.",
    "deleted": "Đã xóa tài khoản vĩnh viễn.",
}


async def _users_page(
    request: Request,
    db: Db,
    current: CurrentUser,
    *,
    status: int = 200,
    error: str | None = None,
    moderation_error: str | None = None,
    form: dict[str, str] | None = None,
    created: str | None = None,
    done: str | None = None,
) -> Response:
    return render(
        request,
        "pages/admin_users.html",
        {
            "users": await admin.list_users(db),
            "error": error,
            "moderation_error": moderation_error,
            "form": form or {},
            "created": created == "1",
            "done_message": _DONE_MESSAGES.get(done or ""),
        },
        current=current,
        nav="admin",
        status=status,
    )


async def _invites_page(
    request: Request,
    db: Db,
    current: CurrentUser,
    *,
    status: int = 200,
    error: str | None = None,
    new_code: str | None = None,
    new_days: int | None = None,
) -> Response:
    context: dict[str, Any] = {
        "invites": await admin.list_invites(db),
        "error": error,
        "new_code": new_code,
        "new_days": new_days,
        "default_days": INVITE_DEFAULT_DAYS,
        "min_days": INVITE_MIN_DAYS,
        "max_days": INVITE_MAX_DAYS,
    }
    return render(
        request,
        "pages/admin_invites.html",
        context,
        current=current,
        nav="admin",
        status=status,
        headers=_NO_STORE if new_code else None,
    )


@router.get("/admin")
async def admin_root(current: AdminUser) -> Response:
    return RedirectResponse("/admin/users", status_code=303)


@router.get("/admin/users")
async def users_page(
    request: Request,
    db: Db,
    current: AdminUser,
    created: str | None = None,
    done: str | None = None,
) -> Response:
    return await _users_page(request, db, current, created=created, done=done)


@router.post("/admin/users", dependencies=[Csrf])
async def create_user(
    request: Request,
    db: Db,
    current: AdminUser,
    email: Annotated[str, Form()] = "",
    display_name: Annotated[str, Form()] = "",
    password: Annotated[str, Form()] = "",
    password_confirm: Annotated[str, Form()] = "",
    role: Annotated[str, Form()] = UserRole.USER.value,
) -> Response:
    form = {"email": email, "display_name": display_name, "role": role}
    try:
        chosen = _ROLES.get(role)
        if chosen is None:
            raise InputError("Vai trò không hợp lệ.", code="INVALID_ROLE")
        # Như CLI hỏi mật khẩu hai lần: gõ nhầm thì người dùng không đăng nhập được.
        if password != password_confirm:
            raise InputError("Hai mật khẩu không khớp.", code="PASSWORD_MISMATCH")
        await auth.create_user(
            db, email=email, password=password, display_name=display_name, role=chosen
        )
        await db.commit()
    except InputError as exc:
        await rollback_keeping_user(db, current)
        return await _users_page(request, db, current, status=400, error=str(exc), form=form)
    # Không đưa email vào URL: query string nằm trong access log.
    return RedirectResponse("/admin/users?created=1", status_code=303)


@router.post("/admin/users/{user_id}/lock", dependencies=[Csrf])
async def lock_user(request: Request, db: Db, current: AdminUser, user_id: UUID) -> Response:
    try:
        await admin.set_user_active(db, actor=current.user, user_id=user_id, is_active=False)
        await db.commit()
    except ConflictError as exc:
        await rollback_keeping_user(db, current)
        return await _users_page(request, db, current, status=409, moderation_error=str(exc))
    return RedirectResponse("/admin/users?done=locked", status_code=303)


@router.post("/admin/users/{user_id}/unlock", dependencies=[Csrf])
async def unlock_user(request: Request, db: Db, current: AdminUser, user_id: UUID) -> Response:
    try:
        await admin.set_user_active(db, actor=current.user, user_id=user_id, is_active=True)
        await db.commit()
    except ConflictError as exc:
        await rollback_keeping_user(db, current)
        return await _users_page(request, db, current, status=409, moderation_error=str(exc))
    return RedirectResponse("/admin/users?done=unlocked", status_code=303)


@router.post("/admin/users/{user_id}/delete", dependencies=[Csrf])
async def delete_user(
    request: Request, db: Db, storage: AppStorage, current: AdminUser, user_id: UUID
) -> Response:
    try:
        await admin.delete_user(db, storage, actor=current.user, user_id=user_id)
    except ConflictError as exc:
        await rollback_keeping_user(db, current)
        return await _users_page(request, db, current, status=409, moderation_error=str(exc))
    return RedirectResponse("/admin/users?done=deleted", status_code=303)


@router.get("/admin/invites")
async def invites_page(request: Request, db: Db, current: AdminUser) -> Response:
    return await _invites_page(request, db, current)


@router.post("/admin/invites", dependencies=[Csrf])
async def create_invite(
    request: Request,
    db: Db,
    current: AdminUser,
    days: Annotated[str, Form()] = "",
) -> Response:
    try:
        value = int(days)
    except ValueError:
        value = 0
    if not INVITE_MIN_DAYS <= value <= INVITE_MAX_DAYS:
        error = f"Số ngày hiệu lực phải từ {INVITE_MIN_DAYS} đến {INVITE_MAX_DAYS}."
        return await _invites_page(request, db, current, status=400, error=error)
    code = await auth.create_invite(db, created_by=current.user.id, expires_in_days=value)
    await db.commit()
    return await _invites_page(request, db, current, new_code=code, new_days=value)


@router.post("/admin/invites/{invite_id}/revoke", dependencies=[Csrf])
async def revoke_invite(request: Request, db: Db, current: AdminUser, invite_id: UUID) -> Response:
    try:
        await admin.revoke_invite(db, invite_id)
        await db.commit()
    except ConflictError as exc:
        await rollback_keeping_user(db, current)
        return await _invites_page(request, db, current, status=409, error=str(exc))
    return RedirectResponse("/admin/invites", status_code=303)
