"""Trang tiến độ, mảnh HTMX tự cập nhật, tiếp tục sau lỗi, hủy (spec web UI §7.4)."""

from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse, Response

from citeproof.core.enums import RunStatus
from citeproof.core.errors import ConflictError
from citeproof.core.settings import Settings
from citeproof.pipeline.config import RunConfig, provider_changed
from citeproof.services import reverify, runs_view
from citeproof.web.deps import AppSettings, ConsentedUser, Csrf, Db, UserDep
from citeproof.web.rendering import render

router = APIRouter()
FINISHED = {RunStatus.COMPLETED, RunStatus.COMPLETED_WITH_WARNINGS}


def _heading(view: runs_view.RunView) -> str:
    if view.status in FINISHED:
        return "Kiểm tra xong"
    if view.status == RunStatus.FAILED:
        return "Kiểm tra tạm dừng"
    if view.status == RunStatus.CANCELLED:
        return "Đã hủy kiểm tra"
    return "Đang kiểm tra"


def _provider_changed(view: runs_view.RunView, settings: Settings) -> bool:
    """Provider LLM đã đổi: ẩn nút "Tiếp tục", chỉ còn "Kiểm tra lại cả bài" (spec §5.4)."""
    return provider_changed(RunConfig.load(view.config), settings)


@router.get("/runs/{run_id}")
async def run_page(
    request: Request, db: Db, settings: AppSettings, current: UserDep, run_id: UUID
) -> Response:
    view = await runs_view.get_run_view(db, user=current.user, run_id=run_id)
    tech = (
        await runs_view.get_tech_details(db, user=current.user, run_id=run_id)
        if current.is_admin
        else None
    )
    return render(
        request,
        "pages/run.html",
        {
            "view": view,
            "tech": tech,
            "heading": _heading(view),
            "finished": FINISHED,
            "provider_changed": _provider_changed(view, settings),
        },
        current=current,
        nav="documents",
    )


@router.get("/runs/{run_id}/progress")
async def run_progress(
    request: Request, db: Db, settings: AppSettings, current: UserDep, run_id: UUID
) -> Response:
    view = await runs_view.get_run_view(db, user=current.user, run_id=run_id)
    return render(
        request,
        "partials/progress.html",
        {
            "view": view,
            "finished": FINISHED,
            "heading": _heading(view),
            "provider_changed": _provider_changed(view, settings),
        },
        current=current,
    )


@router.post("/runs/{run_id}/resume", dependencies=[Csrf])
async def run_resume(
    db: Db, settings: AppSettings, current: ConsentedUser, run_id: UUID
) -> Response:
    await runs_view.resume(db, settings, user=current.user, run_id=run_id)
    await db.commit()
    return RedirectResponse(f"/runs/{run_id}", status_code=303)


@router.post("/runs/{run_id}/cancel", dependencies=[Csrf])
async def run_cancel(db: Db, current: UserDep, run_id: UUID) -> Response:
    """Hủy lần chạy đang chờ/đang chạy; bấm muộn (đã kết thúc) chỉ quay lại trang tiến độ."""
    try:
        await runs_view.cancel(db, user=current.user, run_id=run_id)
    except ConflictError:
        await db.rollback()
    else:
        await db.commit()
    return RedirectResponse(f"/runs/{run_id}", status_code=303)


@router.post("/runs/{run_id}/reverify", dependencies=[Csrf])
async def run_reverify(
    db: Db, settings: AppSettings, current: ConsentedUser, run_id: UUID
) -> Response:
    """Lần chạy con đối chiếu lại các tài liệu vừa tải toàn văn lên (T-505)."""
    child_id = await reverify.start_reverify_uploads(db, settings, user=current.user, run_id=run_id)
    await db.commit()
    return RedirectResponse(f"/runs/{child_id}", status_code=303)


@router.post("/runs/{run_id}/retry-lookups", dependencies=[Csrf])
async def run_retry_lookups(
    db: Db, settings: AppSettings, current: ConsentedUser, run_id: UUID
) -> Response:
    """Lần chạy con tra lại các tài liệu bị lỗi kết nối khi tra cứu (T-505)."""
    child_id = await reverify.start_lookup_retry(db, settings, user=current.user, run_id=run_id)
    await db.commit()
    return RedirectResponse(f"/runs/{child_id}", status_code=303)
