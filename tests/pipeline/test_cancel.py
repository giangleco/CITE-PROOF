"""Hủy lần chạy đang chờ hoặc đang chạy (chức năng #4)."""

import asyncio
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from citeproof.core.enums import JobStatus, RunStatus, StageName
from citeproof.core.errors import InputError, LeaseLostError
from citeproof.db.models import Job, VerificationRun
from citeproof.pipeline.jobs import claim_next, fenced_session, renew_lease
from citeproof.pipeline.runs import cancel_run, complete_stage, create_run, resume_run
from citeproof.pipeline.stages import StageContext, StageRegistry, StageResult
from citeproof.pipeline.worker import work_once
from tests.db.factories import make_document
from tests.pipeline.helpers import CountingStage, pipeline_settings

S = StageName
SessionFactory = async_sessionmaker[AsyncSession]
pytestmark = pytest.mark.db


async def _new_run(session_factory: SessionFactory) -> uuid.UUID:
    async with session_factory() as session:
        doc = await make_document(session)
        run_id = await create_run(
            session, document_id=doc.id, user_id=doc.user_id, config={"variant": "V2"}
        )
        await session.commit()
    return run_id


async def _run(session_factory: SessionFactory, run_id: uuid.UUID) -> VerificationRun:
    async with session_factory() as session:
        return (
            await session.execute(select(VerificationRun).where(VerificationRun.id == run_id))
        ).scalar_one()


async def _jobs(session_factory: SessionFactory, run_id: uuid.UUID) -> dict[StageName, Job]:
    async with session_factory() as session:
        rows = (await session.execute(select(Job).where(Job.run_id == run_id))).scalars()
        return {StageName(job.stage): job for job in rows}


async def _cancel(session_factory: SessionFactory, run_id: uuid.UUID) -> bool:
    async with session_factory() as session:
        cancelled = await cancel_run(session, run_id)
        await session.commit()
    return cancelled


async def test_cancel_queued_run(session_factory: SessionFactory, clean_db: None) -> None:
    run_id = await _new_run(session_factory)
    assert await _cancel(session_factory, run_id) is True
    run = await _run(session_factory, run_id)
    assert run.status == RunStatus.CANCELLED.value
    assert run.finished_at is not None
    job = (await _jobs(session_factory, run_id))[S.S1]
    assert job.status == JobStatus.CANCELLED.value
    assert job.locked_at is None and job.finished_at is not None


async def test_claim_next_skips_cancelled_jobs(
    session_factory: SessionFactory, clean_db: None
) -> None:
    run_id = await _new_run(session_factory)
    await _cancel(session_factory, run_id)
    async with session_factory() as session:
        assert await claim_next(session, "w1", timedelta(minutes=5), max_attempts=3) is None


async def test_cancel_running_job_revokes_lease(
    session_factory: SessionFactory, clean_db: None
) -> None:
    run_id = await _new_run(session_factory)
    async with session_factory() as session:
        job = await claim_next(session, "w1", timedelta(minutes=5), max_attempts=3)
        await session.commit()
    assert job is not None
    assert await _cancel(session_factory, run_id) is True

    async with session_factory() as session:
        assert await renew_lease(session, job, timedelta(minutes=5)) is False
        await session.commit()
    with pytest.raises(LeaseLostError):
        async with fenced_session(session_factory, job):
            pass
    async with session_factory() as session:
        assert await complete_stage(session, job, StageResult(warnings=("muộn",))) is False
        await session.commit()
    run = await _run(session_factory, run_id)
    assert run.status == RunStatus.CANCELLED.value
    jobs = await _jobs(session_factory, run_id)
    assert list(jobs) == [S.S1]
    assert jobs[S.S1].status == JobStatus.CANCELLED.value


async def test_cancel_does_not_touch_done_jobs(
    session_factory: SessionFactory, clean_db: None
) -> None:
    run_id = await _new_run(session_factory)
    async with session_factory() as session:
        await session.execute(
            update(Job).where(Job.run_id == run_id).values(status=JobStatus.DONE.value)
        )
        await session.execute(
            update(VerificationRun)
            .where(VerificationRun.id == run_id)
            .values(status=RunStatus.RUNNING.value)
        )
        await session.commit()
    assert await _cancel(session_factory, run_id) is True
    assert (await _jobs(session_factory, run_id))[S.S1].status == JobStatus.DONE.value


@pytest.mark.parametrize("status", [RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.CANCELLED])
async def test_cancel_finished_run_returns_false(
    session_factory: SessionFactory, clean_db: None, status: RunStatus
) -> None:
    run_id = await _new_run(session_factory)
    async with session_factory() as session:
        await session.execute(
            update(VerificationRun).where(VerificationRun.id == run_id).values(status=status.value)
        )
        await session.commit()
    assert await _cancel(session_factory, run_id) is False
    assert (await _run(session_factory, run_id)).status == status.value


async def test_cancel_missing_run_returns_false(
    session_factory: SessionFactory, clean_db: None
) -> None:
    assert await _cancel(session_factory, uuid.uuid4()) is False


async def test_resume_cancelled_run_rejected(
    session_factory: SessionFactory, clean_db: None
) -> None:
    run_id = await _new_run(session_factory)
    await _cancel(session_factory, run_id)
    async with session_factory() as session:
        with pytest.raises(InputError):
            await resume_run(session, run_id)


class _BlockingStage:
    """S1 chờ mãi; ghi lại việc bị worker hủy giữa chừng."""

    name = S.S1

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.cancelled = False

    async def run(self, ctx: StageContext) -> StageResult:
        self.started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        return StageResult()


async def test_work_once_stops_stage_of_cancelled_run(
    session_factory: SessionFactory, clean_db: None
) -> None:
    settings = pipeline_settings(job_lock_timeout_seconds=2, job_heartbeat_seconds=0.05)
    blocking = _BlockingStage()
    registry = StageRegistry([blocking, *(CountingStage(name) for name in S if name != S.S1)])
    run_id = await _new_run(session_factory)

    worker = asyncio.create_task(work_once(session_factory, registry, "w1", settings))
    await asyncio.wait_for(blocking.started.wait(), timeout=5)
    assert await _cancel(session_factory, run_id) is True
    assert await asyncio.wait_for(worker, timeout=5) is True

    assert blocking.cancelled is True
    run = await _run(session_factory, run_id)
    assert run.status == RunStatus.CANCELLED.value
    jobs = await _jobs(session_factory, run_id)
    assert list(jobs) == [S.S1]
    assert jobs[S.S1].status == JobStatus.CANCELLED.value
