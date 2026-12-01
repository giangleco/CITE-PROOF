import re

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from citeproof.core.enums import JobStatus, RunStatus, StageName, UserRole
from citeproof.core.settings import Settings
from citeproof.db.models import User, VerificationRun
from citeproof.pipeline.stages import StageRegistry
from tests.pipeline.helpers import drain, pipeline_settings
from tests.services.helpers import new_run, set_jobs, set_run
from tests.web.conftest import login, make_account, page_csrf

SessionFactory = async_sessionmaker[AsyncSession]


async def _run_for(s: AsyncSession, settings: Settings) -> object:
    user = (await s.execute(select(User))).scalar_one()
    return await new_run(s, settings, user)


@pytest.mark.db
async def test_progress_fragment_polls_only_while_active(
    client: httpx.AsyncClient, session_factory: SessionFactory, web_settings: Settings
) -> None:
    await login(client, session_factory)
    async with session_factory() as s:
        run_id = await _run_for(s, web_settings)
    body = (await client.get(f"/runs/{run_id}/progress", headers={"HX-Request": "true"})).text
    assert 'hx-trigger="every 2s"' in body and "<html" not in body
    assert "Đọc tài liệu" in body
    async with session_factory() as s:
        await set_jobs(s, run_id, {st: JobStatus.DONE for st in StageName})  # type: ignore[arg-type]
        await set_run(s, run_id, status=RunStatus.COMPLETED)  # type: ignore[arg-type]
    body = (await client.get(f"/runs/{run_id}/progress", headers={"HX-Request": "true"})).text
    assert "hx-trigger" not in body and "Mở báo cáo" in body


@pytest.mark.db
async def test_run_page_shows_failure_and_resume(
    client: httpx.AsyncClient, session_factory: SessionFactory, web_settings: Settings
) -> None:
    await login(client, session_factory)
    async with session_factory() as s:
        run_id = await _run_for(s, web_settings)
        await set_jobs(s, run_id, {StageName.S1: JobStatus.FAILED})  # type: ignore[arg-type]
        await set_run(
            s,
            run_id,
            status=RunStatus.FAILED,  # type: ignore[arg-type]
            error={"stage": "S1", "type": "InputError", "message": "Lỗi mô phỏng ở bước 1"},
        )
    html = (await client.get(f"/runs/{run_id}")).text
    assert "Lỗi mô phỏng ở bước 1. Các bước trước vẫn giữ nguyên." in html
    assert "Tiếp tục từ bước 1" in html
    response = await client.post(
        f"/runs/{run_id}/resume", data={"csrf_token": await page_csrf(client, f"/runs/{run_id}")}
    )
    assert response.status_code == 303
    async with session_factory() as s:
        run = (await s.execute(select(VerificationRun))).scalar_one()
    assert run.status == RunStatus.RUNNING.value


@pytest.mark.db
async def test_resume_post_requires_csrf(
    client: httpx.AsyncClient, session_factory: SessionFactory, web_settings: Settings
) -> None:
    await login(client, session_factory)
    async with session_factory() as s:
        run_id = await _run_for(s, web_settings)
    assert (await client.post(f"/runs/{run_id}/resume")).status_code == 403


@pytest.mark.db
async def test_tech_details_admin_only(
    client: httpx.AsyncClient, session_factory: SessionFactory, web_settings: Settings
) -> None:
    await login(client, session_factory)
    async with session_factory() as s:
        run_id = await _run_for(s, web_settings)
    assert "Chi tiết kỹ thuật" not in (await client.get(f"/runs/{run_id}")).text
    client.cookies.clear()
    await login(client, session_factory, email="ad@b.vn", role=UserRole.ADMIN)
    async with session_factory() as s:
        admin = (await s.execute(select(User).where(User.email == "ad@b.vn"))).scalar_one()
        admin_run = await new_run(s, web_settings, admin)
    html = (await client.get(f"/runs/{admin_run}")).text
    assert "Chi tiết kỹ thuật" in html and "[chưa có]" in html


@pytest.mark.db
async def test_tech_details_show_step_duration(
    client: httpx.AsyncClient, session_factory: SessionFactory, web_settings: Settings
) -> None:
    await login(client, session_factory, email="ad@b.vn", role=UserRole.ADMIN)
    async with session_factory() as s:
        run_id = await _run_for(s, web_settings)
    await drain(session_factory, StageRegistry.noop(), pipeline_settings())
    html = (await client.get(f"/runs/{run_id}")).text
    assert len(re.findall(r"<td>\d+\.\d{2} s</td>", html)) == len(StageName)


@pytest.mark.db
async def test_foreign_run_page_404(
    client: httpx.AsyncClient, session_factory: SessionFactory, web_settings: Settings
) -> None:
    await login(client, session_factory, email="a@b.vn")
    async with session_factory() as s:
        owner = (await s.execute(select(User))).scalar_one()
        run_id = await new_run(s, web_settings, owner)
    client.cookies.clear()
    await login(client, session_factory, email="b@b.vn")
    assert (await client.get(f"/runs/{run_id}")).status_code == 404
    assert (await client.get(f"/runs/{run_id}/progress")).status_code == 404


@pytest.mark.db
async def test_cancel_button_only_while_active(
    client: httpx.AsyncClient, session_factory: SessionFactory, web_settings: Settings
) -> None:
    await login(client, session_factory)
    async with session_factory() as s:
        run_id = await _run_for(s, web_settings)
    html = (await client.get(f"/runs/{run_id}")).text
    assert f'action="/runs/{run_id}/cancel"' in html
    assert 'data-dialog="cancel-dialog"' in html
    async with session_factory() as s:
        await set_run(s, run_id, status=RunStatus.COMPLETED)  # type: ignore[arg-type]
    html = (await client.get(f"/runs/{run_id}")).text
    assert f'action="/runs/{run_id}/cancel"' not in html
    assert 'data-dialog="cancel-dialog"' not in html


@pytest.mark.db
async def test_cancel_post_cancels_and_redirects(
    client: httpx.AsyncClient, session_factory: SessionFactory, web_settings: Settings
) -> None:
    await login(client, session_factory)
    async with session_factory() as s:
        run_id = await _run_for(s, web_settings)
    token = await page_csrf(client, f"/runs/{run_id}")
    response = await client.post(f"/runs/{run_id}/cancel", data={"csrf_token": token})
    assert response.status_code == 303
    assert response.headers["location"] == f"/runs/{run_id}"
    async with session_factory() as s:
        run = await s.get(VerificationRun, run_id)
        assert run is not None and run.status == RunStatus.CANCELLED.value
    html = (await client.get(f"/runs/{run_id}")).text
    assert "Đã hủy kiểm tra" in html
    assert "Lần kiểm tra này đã bị hủy." in html
    assert '<span class="step-state">Đã hủy</span>' in html


@pytest.mark.db
async def test_cancel_post_requires_csrf(
    client: httpx.AsyncClient, session_factory: SessionFactory, web_settings: Settings
) -> None:
    await login(client, session_factory)
    async with session_factory() as s:
        run_id = await _run_for(s, web_settings)
    assert (await client.post(f"/runs/{run_id}/cancel")).status_code == 403


@pytest.mark.db
async def test_cancel_finished_run_redirects_without_change(
    client: httpx.AsyncClient, session_factory: SessionFactory, web_settings: Settings
) -> None:
    await login(client, session_factory)
    async with session_factory() as s:
        run_id = await _run_for(s, web_settings)
    token = await page_csrf(client, f"/runs/{run_id}")
    async with session_factory() as s:
        await set_run(s, run_id, status=RunStatus.COMPLETED)  # type: ignore[arg-type]
    response = await client.post(f"/runs/{run_id}/cancel", data={"csrf_token": token})
    assert response.status_code == 303
    async with session_factory() as s:
        run = await s.get(VerificationRun, run_id)
        assert run is not None and run.status == RunStatus.COMPLETED.value


@pytest.mark.db
async def test_cancel_other_users_run_404(
    client: httpx.AsyncClient, session_factory: SessionFactory, web_settings: Settings
) -> None:
    owner = await make_account(session_factory, email="chu@b.vn")
    async with session_factory() as s:
        run_id = await new_run(s, web_settings, owner)
    await login(client, session_factory)
    token = await page_csrf(client, "/documents")
    response = await client.post(f"/runs/{run_id}/cancel", data={"csrf_token": token})
    assert response.status_code == 404


@pytest.mark.db
async def test_cancelled_run_offers_full_rerun(
    client: httpx.AsyncClient, session_factory: SessionFactory, web_settings: Settings
) -> None:
    await login(client, session_factory)
    async with session_factory() as s:
        run_id = await _run_for(s, web_settings)
        await set_run(s, run_id, status=RunStatus.CANCELLED)  # type: ignore[arg-type]
        document_id = (await s.get(VerificationRun, run_id)).document_id  # type: ignore[union-attr]
    html = (await client.get(f"/runs/{run_id}")).text
    assert f'action="/documents/{document_id}/runs"' in html
    assert "Kiểm tra lại cả bài" in html


@pytest.mark.db
async def test_cancelled_child_run_links_back_to_parent_report(
    client: httpx.AsyncClient, session_factory: SessionFactory, web_settings: Settings
) -> None:
    await login(client, session_factory)
    async with session_factory() as s:
        parent_id = await _run_for(s, web_settings)
        await set_run(s, parent_id, status=RunStatus.COMPLETED)  # type: ignore[arg-type]
        child_id = await _run_for(s, web_settings)
        await set_run(
            s,
            child_id,
            parent_run_id=parent_id,
            status=RunStatus.CANCELLED,  # type: ignore[arg-type]
        )
    html = (await client.get(f"/runs/{child_id}")).text
    assert f'href="/runs/{parent_id}/report"' in html


@pytest.mark.db
async def test_cancel_dialog_mentions_quota_only_for_full_runs(
    client: httpx.AsyncClient, session_factory: SessionFactory, web_settings: Settings
) -> None:
    await login(client, session_factory)
    async with session_factory() as s:
        parent_id = await _run_for(s, web_settings)
        child_id = await _run_for(s, web_settings)
        await set_run(s, child_id, parent_run_id=parent_id)
    quota = "Lần hủy vẫn tính vào hạn mức trong ngày."
    assert quota in (await client.get(f"/runs/{parent_id}")).text
    child_html = (await client.get(f"/runs/{child_id}")).text
    assert 'id="cancel-dialog"' in child_html
    assert quota not in child_html
    assert "kết quả dở dang không được lưu" not in child_html
