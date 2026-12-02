"""Xóa tài liệu và xóa tài khoản theo `08` §4.5 (FR-62, phần giao diện của T-605).

Thứ tự khi xóa tài liệu: phản hồi trỏ tới kết quả của tài liệu; bỏ liên kết nội dung
của `llm_calls` (`cache_key = NULL`); xóa tài liệu (cascade); xóa `works` mẫu không còn
ai dùng; commit; rồi mới xóa file trong storage và dọn thư mục mồ côi của người dùng.
Lỗi xóa file chỉ được log, không chặn người dùng; lần xóa sau sẽ dọn lại.
"""

import logging
from uuid import UUID

from sqlalchemy import delete, exists, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from citeproof.core.enums import UserRole
from citeproof.core.errors import AuthError, ConflictError, NotFoundError
from citeproof.core.settings import Settings
from citeproof.db.models import (
    ClaimVerification,
    Document,
    Feedback,
    Invite,
    LLMCall,
    ReferenceCheck,
    SourceFile,
    User,
    VerificationRun,
    WebSession,
    Work,
)
from citeproof.services import auth
from citeproof.services.sample import SAMPLE_METADATA_SOURCE
from citeproof.storage import Storage, document_prefix

logger = logging.getLogger(__name__)


async def _purge_document_rows(session: AsyncSession, document: Document) -> None:
    run_ids = select(VerificationRun.id).where(VerificationRun.document_id == document.id)
    cv_ids = select(ClaimVerification.id).where(ClaimVerification.run_id.in_(run_ids))
    rc_ids = select(ReferenceCheck.id).where(ReferenceCheck.run_id.in_(run_ids))
    work_ids = list(
        (
            await session.execute(
                select(ReferenceCheck.work_id).where(
                    ReferenceCheck.run_id.in_(run_ids), ReferenceCheck.work_id.is_not(None)
                )
            )
        ).scalars()
    )
    await session.execute(
        delete(Feedback).where(or_(Feedback.target_id.in_(cv_ids), Feedback.target_id.in_(rc_ids)))
    )
    await session.execute(
        update(LLMCall)
        .where(
            or_(
                LLMCall.run_id.in_(run_ids),
                LLMCall.cache_namespace == f"doc:{document.id}",
            )
        )
        .values(cache_key=None)
        .execution_options(synchronize_session=False)
    )
    await session.execute(delete(Document).where(Document.id == document.id))
    if work_ids:
        await session.execute(
            delete(Work).where(
                Work.id.in_(work_ids),
                Work.metadata_source == SAMPLE_METADATA_SOURCE,
                ~exists().where(ReferenceCheck.work_id == Work.id),
                ~exists().where(SourceFile.work_id == Work.id),
            )
        )


async def _cleanup_storage(
    session: AsyncSession, storage: Storage, user_id: UUID, removed: list[UUID]
) -> None:
    try:
        for document_id in removed:
            await storage.delete_prefix(document_prefix(user_id, document_id))
        known = {
            str(i)
            for i in (
                await session.execute(select(Document.id).where(Document.user_id == user_id))
            ).scalars()
        }
        for child in await storage.list_children(f"documents/{user_id}"):
            if child not in known:
                await storage.delete_prefix(f"documents/{user_id}/{child}")
    except (OSError, ValueError) as exc:
        logger.warning("storage_cleanup_failed", extra={"error_type": type(exc).__name__})


async def delete_document(
    session: AsyncSession, storage: Storage, *, user: User, document_id: UUID
) -> None:
    document = (
        await session.execute(
            select(Document).where(Document.id == document_id, Document.user_id == user.id)
        )
    ).scalar_one_or_none()
    if document is None:
        raise NotFoundError()
    await _purge_document_rows(session, document)
    await session.commit()
    await _cleanup_storage(session, storage, user.id, [document_id])


LAST_ADMIN_MESSAGE = "Không thể khóa hoặc xóa quản trị viên đang hoạt động cuối cùng."


async def ensure_not_last_active_admin(session: AsyncSession, *, user_id: UUID) -> User:
    """Khóa dòng người dùng đích và các admin đang hoạt động theo thứ tự `id` (tránh deadlock),
    trả về người dùng đích và chặn nếu thao tác làm hệ thống mất admin hoạt động cuối cùng."""
    await session.execute(
        select(User.id)
        .where(
            User.deleted_at.is_(None),
            or_(
                User.id == user_id,
                (User.role == UserRole.ADMIN.value) & User.is_active.is_(True),
            ),
        )
        .order_by(User.id)
        .with_for_update()
    )
    target = (
        await session.execute(select(User).where(User.id == user_id, User.deleted_at.is_(None)))
    ).scalar_one_or_none()
    if target is None:
        raise NotFoundError()
    if target.role == UserRole.ADMIN.value and target.is_active:
        other_active_admin = await session.scalar(
            select(User.id)
            .where(
                User.role == UserRole.ADMIN.value,
                User.is_active.is_(True),
                User.deleted_at.is_(None),
                User.id != target.id,
            )
            .limit(1)
        )
        if other_active_admin is None:
            raise ConflictError(LAST_ADMIN_MESSAGE, code="LAST_ADMIN_REQUIRED")
    return target


async def purge_user(session: AsyncSession, storage: Storage, *, user: User) -> None:
    """Xóa vĩnh viễn người dùng cùng toàn bộ tài liệu, phiên, phản hồi, mã mời chưa dùng và file."""
    user_id = user.id
    documents = list(
        (await session.execute(select(Document).where(Document.user_id == user_id))).scalars()
    )
    for document in documents:
        await _purge_document_rows(session, document)
    await session.execute(delete(Feedback).where(Feedback.user_id == user_id))
    await session.execute(
        delete(Invite).where(Invite.created_by == user_id, Invite.used_at.is_(None))
    )
    await session.execute(delete(WebSession).where(WebSession.user_id == user_id))
    await session.execute(delete(User).where(User.id == user_id))
    await session.commit()
    try:
        await storage.delete_prefix(f"documents/{user_id}")
    except (OSError, ValueError) as exc:
        logger.warning("storage_cleanup_failed", extra={"error_type": type(exc).__name__})


async def delete_account(
    session: AsyncSession,
    storage: Storage,
    settings: Settings,
    *,
    user: User,
    password: str,
    ip: str,
) -> None:
    """Xóa tài khoản sau khi kiểm mật khẩu như một lần đăng nhập (có giới hạn số lần sai).

    Mật khẩu sai → `AuthError` (đã quá số lần → `RateLimitedError`); caller commit cả khi
    `AuthError` để lần sai được ghi lại.
    """
    try:
        await auth.authenticate(session, settings, email=user.email, password=password, ip=ip)
    except AuthError as exc:
        if exc.code == "ACCOUNT_LOCKED":
            raise
        raise AuthError("Mật khẩu không đúng.", code="WRONG_PASSWORD") from None
    target = await ensure_not_last_active_admin(session, user_id=user.id)
    await purge_user(session, storage, user=target)
