"""Endpoint đọc tài liệu, lần chạy và kết quả của REST API (chức năng #10, `09` §4.3).

Dùng lại đúng service của giao diện web (cùng kiểm tra quyền sở hữu: tài nguyên của người khác
là 404). View báo cáo là model Pydantic dùng chung (`schemas.report`), trả thẳng dạng JSON.
"""

import base64
import json
from datetime import datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Query
from fastapi.responses import Response
from sqlalchemy import select

from citeproof.api.deps import ApiUser
from citeproof.core.enums import ClaimStatus, ReferenceStatus
from citeproof.core.errors import InputError
from citeproof.db.models import VerificationRun
from citeproof.services import documents, report, runs_view
from citeproof.services.report_pdf import PdfBusyError, render_pdf
from citeproof.web.deps import Db
from citeproof.web.rendering import render_print_html

router = APIRouter(tags=["runs"])
MAX_LIMIT = 100


def _encode_cursor(created_at: datetime, document_id: UUID) -> str:
    raw = json.dumps([created_at.isoformat(), str(document_id)]).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode_cursor(cursor: str) -> tuple[datetime, UUID]:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        created, document_id = json.loads(base64.urlsafe_b64decode(padded))
        return datetime.fromisoformat(created), UUID(document_id)
    except (ValueError, TypeError) as exc:
        raise InputError("cursor không hợp lệ.", code="INVALID_INPUT") from exc


@router.get("/documents")
async def list_documents(
    principal: ApiUser, db: Db, limit: int = 20, cursor: str | None = None
) -> dict[str, Any]:
    if not 1 <= limit <= MAX_LIMIT:
        raise InputError(f"limit phải từ 1 đến {MAX_LIMIT}.", code="INVALID_INPUT")
    rows = await documents.list_documents(db, user=principal.user)  # mới nhất trước, rồi id
    if cursor:
        after_created, after_id = _decode_cursor(cursor)
        # Cùng thứ tự với `list_documents`: `created_at` giảm dần, rồi `id` tăng dần.
        rows = [
            r
            for r in rows
            if r.created_at < after_created
            or (r.created_at == after_created and str(r.id) > str(after_id))
        ]
    page = rows[:limit]
    more = len(rows) > limit
    return {
        "items": [
            {
                "id": str(r.id),
                "name": r.name,
                "kind": r.kind.value,
                "is_sample": r.is_sample,
                "created_at": r.created_at.isoformat(),
                "latest_run_id": str(r.latest_run_id) if r.latest_run_id else None,
                "latest_run_status": r.latest_run_status.value if r.latest_run_status else None,
                "done_stages": r.done_stages,
            }
            for r in page
        ],
        "next_cursor": _encode_cursor(page[-1].created_at, page[-1].id) if more else None,
    }


@router.get("/documents/{document_id}")
async def get_document(principal: ApiUser, db: Db, document_id: UUID) -> dict[str, Any]:
    document = await documents.get_own_document(db, user=principal.user, document_id=document_id)
    runs = (
        await db.execute(
            select(VerificationRun.id, VerificationRun.status, VerificationRun.created_at)
            .where(
                VerificationRun.document_id == document.id,
                VerificationRun.user_id == principal.user.id,
            )
            .order_by(VerificationRun.created_at.desc())
        )
    ).all()
    return {
        "id": str(document.id),
        "name": document.filename,
        "kind": document.kind,
        "language": document.language,
        "created_at": document.created_at.isoformat(),
        "runs": [
            {"id": str(r.id), "status": r.status, "created_at": r.created_at.isoformat()}
            for r in runs
        ],
    }


@router.get("/runs/{run_id}")
async def get_run(principal: ApiUser, db: Db, run_id: UUID) -> dict[str, Any]:
    view = await runs_view.get_run_view(db, user=principal.user, run_id=run_id)
    return {
        "id": str(view.id),
        "document_id": str(view.document_id),
        "parent_run_id": str(view.parent_run_id) if view.parent_run_id else None,
        "status": view.status.value,
        "is_active": view.is_active,
        "stages": [
            {"stage": step.stage.value, "status": step.state.upper(), "attempts": step.attempts}
            for step in view.steps
        ],
        "failed_stage": view.failed_stage.value if view.failed_stage else None,
        "error_message": view.error_message,
        "created_at": view.created_at.isoformat(),
        "finished_at": view.finished_at.isoformat() if view.finished_at else None,
    }


@router.get("/runs/{run_id}/references")
async def list_references(
    principal: ApiUser, db: Db, run_id: UUID, status: ReferenceStatus | None = None
) -> dict[str, Any]:
    header, items = await report.list_references(
        db, user=principal.user, run_id=run_id, status=status
    )
    return {
        "run": header.model_dump(mode="json"),
        "items": [i.model_dump(mode="json") for i in items],
    }


@router.get("/runs/{run_id}/claims")
async def list_claims(
    principal: ApiUser,
    db: Db,
    run_id: UUID,
    status: ClaimStatus | None = None,
    reference: int | None = Query(default=None, description="Số thứ tự tài liệu tham khảo"),
    flagged: bool = False,
) -> dict[str, Any]:
    header, items = await report.list_claims(
        db, user=principal.user, run_id=run_id, status=status, ref_index=reference, flagged=flagged
    )
    return {
        "run": header.model_dump(mode="json"),
        "items": [i.model_dump(mode="json") for i in items],
    }


@router.get("/runs/{run_id}/claims/{claim_verification_id}")
async def get_claim(
    principal: ApiUser, db: Db, run_id: UUID, claim_verification_id: UUID
) -> dict[str, Any]:
    sheet = await report.get_claim_sheet(
        db, user=principal.user, run_id=run_id, claim_verification_id=claim_verification_id
    )
    result: dict[str, Any] = sheet.model_dump(mode="json")
    return result


@router.get("/runs/{run_id}/missing-sources")
async def list_missing(principal: ApiUser, db: Db, run_id: UUID) -> dict[str, Any]:
    header, items = await report.list_missing(db, user=principal.user, run_id=run_id)
    return {
        "run": header.model_dump(mode="json"),
        "items": [i.model_dump(mode="json") for i in items],
    }


@router.get("/runs/{run_id}/report")
async def get_report(principal: ApiUser, db: Db, run_id: UUID, format: str = "md") -> Response:
    """Báo cáo `md`, `html` (bản in) hoặc `pdf` (FR-53)."""
    if format == "md":
        text = await report.render_markdown(db, user=principal.user, run_id=run_id)
        return Response(content=text, media_type="text/markdown; charset=utf-8")
    if format not in ("html", "pdf"):
        raise InputError("format phải là md, html hoặc pdf.", code="INVALID_INPUT")
    context = await report.render_print_context(db, user=principal.user, run_id=run_id)
    if format == "html":
        return Response(content=render_print_html(context), media_type="text/html; charset=utf-8")
    html = render_print_html(context, pdf=True)
    await db.commit()  # trả kết nối về pool trước khi render
    try:
        data = await render_pdf(html)
    except PdfBusyError:
        return Response(
            content=json.dumps(
                {"error": {"code": "BUSY", "message": "Máy chủ đang bận tạo PDF.", "details": {}}}
            ),
            status_code=503,
            media_type="application/json",
            headers={"Retry-After": "30"},
        )
    return Response(
        content=data, media_type="application/pdf", headers={"Cache-Control": "no-store"}
    )
