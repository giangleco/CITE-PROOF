"""Endpoint ghi của REST API (chức năng #10, `09` §4.3): tài liệu, lần chạy, nguồn, phản hồi.

Thao tác tạo việc cho LLM/nguồn ngoài (tải bài, tạo/tiếp tục/kiểm lại lần chạy, tải nguồn) cần
đồng ý dữ liệu như giao diện web (`ApiConsentedUser`). Tùy chọn lần chạy (biến thể, X1/X2, A1)
chỉ có tác dụng với admin. Dùng lại đúng service của web.
"""

from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, File, Form, Request, Response, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from citeproof.api.deps import ApiConsentedUser, ApiPrincipal, ApiUser
from citeproof.api.routes.runs import get_run
from citeproof.core.enums import FeedbackVerdict, Verifier
from citeproof.core.errors import AuthError, InputError
from citeproof.services import deletion, documents, feedback, reverify, runs_view, sources
from citeproof.services.documents import ADMIN_VARIANTS, DEFAULT_OPTIONS, RunOptions
from citeproof.web.deps import AppSettings, AppStorage, Db

router = APIRouter(tags=["actions"])


class RunOptionsIn(BaseModel):
    variant: str | None = None
    cross_lingual: Literal["X1", "X2"] = "X2"
    resolver_enabled: bool = False


class TextDocumentIn(RunOptionsIn):
    title: str | None = None
    body: str = ""
    references: str = ""


class PasswordIn(BaseModel):
    password: str = ""


class FeedbackIn(BaseModel):
    verdict: FeedbackVerdict
    comment: str | None = Field(default=None, max_length=2000)


def _options(principal: ApiPrincipal, payload: RunOptionsIn) -> RunOptions:
    """Tùy chọn của admin; người dùng thường luôn chạy mặc định (như form web)."""
    if not principal.is_admin:
        return DEFAULT_OPTIONS
    allowed = {v.value for v in ADMIN_VARIANTS}
    variant = Verifier(payload.variant) if payload.variant in allowed else documents.DEFAULT_VARIANT
    return RunOptions(
        variant=variant,
        cross_lingual=payload.cross_lingual,
        resolver_enabled=payload.resolver_enabled,
    )


def _too_large(exc: InputError) -> JSONResponse | None:
    if exc.code != "FILE_TOO_LARGE":
        return None
    body = {"error": {"code": exc.code, "message": str(exc), "details": {}}}
    return JSONResponse(status_code=413, content=body)


@router.delete("/me", status_code=204)
async def delete_me(
    request: Request,
    principal: ApiUser,
    db: Db,
    storage: AppStorage,
    settings: AppSettings,
    payload: PasswordIn,
) -> Response:
    """Xóa tài khoản. Mật khẩu sai → 400 `WRONG_PASSWORD` (không phải 401: token vẫn hợp lệ);
    lần sai tính vào giới hạn đăng nhập, quá số lần → 429 `RATE_LIMITED`."""
    ip = request.client.host if request.client else "unknown"
    try:
        await deletion.delete_account(
            db, storage, settings, user=principal.user, password=payload.password, ip=ip
        )
    except AuthError as exc:
        await db.commit()  # ghi lại lần nhập sai
        raise InputError(str(exc), code=exc.code) from None
    return Response(status_code=204)


@router.post("/documents", status_code=201, response_model=None)
async def upload_document(
    principal: ApiConsentedUser,
    db: Db,
    storage: AppStorage,
    settings: AppSettings,
    file: Annotated[UploadFile | None, File()] = None,
    variant: Annotated[str | None, Form()] = None,
    cross_lingual: Annotated[Literal["X1", "X2"], Form()] = "X2",
    resolver_enabled: Annotated[bool, Form()] = False,
) -> dict[str, str] | JSONResponse:
    if file is None:
        raise InputError("Hãy gửi một tệp PDF hoặc DOCX (trường file).", code="EMPTY_FILE")
    options = _options(
        principal,
        RunOptionsIn(
            variant=variant, cross_lingual=cross_lingual, resolver_enabled=resolver_enabled
        ),
    )
    try:
        data = await documents.read_upload(file, settings.max_upload_bytes)
    except InputError as exc:
        if (response := _too_large(exc)) is not None:
            return response
        raise
    document, run_id = await documents.create_file_document(
        db,
        storage,
        settings,
        user=principal.user,
        filename=file.filename,
        data=data,
        options=options,
    )
    try:
        await db.commit()
    except Exception:
        await storage.delete(document.storage_key)
        raise
    return {"document_id": str(document.id), "run_id": str(run_id)}


@router.post("/documents/text", status_code=201)
async def submit_text(
    principal: ApiConsentedUser,
    db: Db,
    storage: AppStorage,
    settings: AppSettings,
    payload: TextDocumentIn,
) -> dict[str, str]:
    document, run_id = await documents.create_text_document(
        db,
        storage,
        settings,
        user=principal.user,
        title=payload.title,
        body=payload.body,
        references=payload.references,
        options=_options(principal, payload),
    )
    try:
        await db.commit()
    except Exception:
        await storage.delete(document.storage_key)
        raise
    return {"document_id": str(document.id), "run_id": str(run_id)}


@router.delete("/documents/{document_id}", status_code=204)
async def delete_document(
    principal: ApiUser, db: Db, storage: AppStorage, document_id: UUID
) -> Response:
    await deletion.delete_document(db, storage, user=principal.user, document_id=document_id)
    return Response(status_code=204)


@router.post("/documents/{document_id}/runs", status_code=201)
async def start_run(
    principal: ApiConsentedUser,
    db: Db,
    settings: AppSettings,
    document_id: UUID,
    payload: RunOptionsIn | None = None,
) -> dict[str, str]:
    """Body tùy chọn: không gửi → tùy chọn mặc định."""
    document = await documents.get_own_document(db, user=principal.user, document_id=document_id)
    options = _options(principal, payload or RunOptionsIn())
    run_id = await documents.start_run(
        db, settings, user=principal.user, document=document, options=options
    )
    await db.commit()
    return {"run_id": str(run_id)}


@router.post("/runs/{run_id}/cancel")
async def cancel_run(principal: ApiUser, db: Db, run_id: UUID) -> dict[str, Any]:
    """Hủy lần chạy đang chờ/chạy; đã hủy rồi thì thôi; đã kết thúc → 409 `RUN_NOT_ACTIVE`."""
    await runs_view.cancel(db, user=principal.user, run_id=run_id)
    await db.commit()
    return await get_run(principal, db, run_id)


@router.post("/runs/{run_id}/resume")
async def resume_run(
    principal: ApiConsentedUser, db: Db, settings: AppSettings, run_id: UUID
) -> dict[str, Any]:
    await runs_view.resume(db, settings, user=principal.user, run_id=run_id)
    await db.commit()
    return await get_run(principal, db, run_id)


@router.post("/runs/{run_id}/reverify", status_code=201)
async def reverify_uploads(
    principal: ApiConsentedUser, db: Db, settings: AppSettings, run_id: UUID
) -> dict[str, str]:
    child_id = await reverify.start_reverify_uploads(
        db, settings, user=principal.user, run_id=run_id
    )
    await db.commit()
    return {"run_id": str(child_id)}


@router.post("/runs/{run_id}/retry-lookups", status_code=201)
async def retry_lookups(
    principal: ApiConsentedUser, db: Db, settings: AppSettings, run_id: UUID
) -> dict[str, str]:
    child_id = await reverify.start_lookup_retry(db, settings, user=principal.user, run_id=run_id)
    await db.commit()
    return {"run_id": str(child_id)}


@router.post(
    "/runs/{run_id}/reference-entries/{reference_entry_id}/source-file",
    status_code=201,
    response_model=None,
)
async def upload_source(
    principal: ApiConsentedUser,
    db: Db,
    storage: AppStorage,
    settings: AppSettings,
    run_id: UUID,
    reference_entry_id: UUID,
    file: Annotated[UploadFile | None, File()] = None,
) -> dict[str, Any] | JSONResponse:
    if file is None:
        raise InputError(
            "Hãy gửi tệp PDF của tài liệu được trích (trường file).", code="EMPTY_FILE"
        )
    try:
        data = await documents.read_upload(file, settings.max_upload_bytes)
    except InputError as exc:
        if (response := _too_large(exc)) is not None:
            return response
        raise
    uploaded = await sources.upload_source(
        db,
        storage,
        settings,
        user=principal.user,
        run_id=run_id,
        reference_entry_id=reference_entry_id,
        data=data,
    )
    await db.commit()
    return {"source_file_id": str(uploaded.source_file_id)}


@router.post("/claim-verifications/{claim_verification_id}/feedback")
async def submit_feedback(
    principal: ApiUser, db: Db, claim_verification_id: UUID, payload: FeedbackIn
) -> dict[str, str]:
    await feedback.save_feedback(
        db,
        user=principal.user,
        claim_verification_id=claim_verification_id,
        verdict=payload.verdict,
        comment=payload.comment,
    )
    await db.commit()
    return {"status": "saved"}
