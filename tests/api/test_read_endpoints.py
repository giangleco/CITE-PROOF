"""Endpoint đọc của REST API: tài liệu, lần chạy, kết quả, báo cáo (chức năng #10)."""

import uuid

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.web.conftest import login
from tests.web.report_helpers import sample_run

SessionFactory = async_sessionmaker[AsyncSession]
pytestmark = pytest.mark.db


async def test_documents_list_paginates_and_detail(
    client: httpx.AsyncClient, session_factory: SessionFactory
) -> None:
    run_id = await sample_run(client, session_factory)
    page = (await client.get("/api/v1/documents?limit=1")).json()
    assert len(page["items"]) == 1
    item = page["items"][0]
    assert item["latest_run_id"] == str(run_id)
    assert set(item) >= {"id", "name", "kind", "created_at", "latest_run_status"}
    detail = (await client.get(f"/api/v1/documents/{item['id']}")).json()
    assert detail["id"] == item["id"]
    assert [r["id"] for r in detail["runs"]] == [str(run_id)]
    if page["next_cursor"]:
        second = (
            await client.get(f"/api/v1/documents?limit=1&cursor={page['next_cursor']}")
        ).json()
        assert second["items"][0]["id"] != item["id"]
    bad = await client.get("/api/v1/documents?limit=0")
    assert bad.status_code == 400 and bad.json()["error"]["code"] == "INVALID_INPUT"


async def test_run_and_results(client: httpx.AsyncClient, session_factory: SessionFactory) -> None:
    run_id = await sample_run(client, session_factory)
    run = (await client.get(f"/api/v1/runs/{run_id}")).json()
    assert run["id"] == str(run_id) and run["status"] in {"COMPLETED", "COMPLETED_WITH_WARNINGS"}
    assert [s["stage"] for s in run["stages"]] == [f"S{i}" for i in range(1, 10)]
    refs = (await client.get(f"/api/v1/runs/{run_id}/references")).json()
    assert refs["run"]["run_id"] == str(run_id) and refs["items"]
    claims = (await client.get(f"/api/v1/runs/{run_id}/claims")).json()
    assert claims["items"]
    first = claims["items"][0]
    sheet = (await client.get(f"/api/v1/runs/{run_id}/claims/{first['id']}")).json()
    assert sheet["id"] == first["id"]
    missing = (await client.get(f"/api/v1/runs/{run_id}/missing-sources")).json()
    assert "items" in missing


async def test_report_formats(client: httpx.AsyncClient, session_factory: SessionFactory) -> None:
    run_id = await sample_run(client, session_factory)
    md = await client.get(f"/api/v1/runs/{run_id}/report?format=md")
    assert md.status_code == 200 and md.headers["content-type"].startswith("text/markdown")
    html = await client.get(f"/api/v1/runs/{run_id}/report?format=html")
    assert html.headers["content-type"].startswith("text/html") and "<html" in html.text
    pdf = await client.get(f"/api/v1/runs/{run_id}/report?format=pdf")
    assert pdf.headers["content-type"] == "application/pdf" and pdf.content.startswith(b"%PDF-")
    bad = await client.get(f"/api/v1/runs/{run_id}/report?format=docx")
    assert bad.status_code == 400 and bad.json()["error"]["code"] == "INVALID_INPUT"


async def test_other_users_resources_are_404(
    client: httpx.AsyncClient, session_factory: SessionFactory
) -> None:
    run_id = await sample_run(client, session_factory, email="chu@b.vn")
    client.cookies.clear()
    await login(client, session_factory, email="khac@b.vn")
    for path in (
        f"/api/v1/runs/{run_id}",
        f"/api/v1/runs/{run_id}/references",
        f"/api/v1/runs/{run_id}/claims",
        f"/api/v1/runs/{run_id}/missing-sources",
        f"/api/v1/runs/{run_id}/report?format=md",
        f"/api/v1/documents/{uuid.uuid4()}",
    ):
        response = await client.get(path)
        assert response.status_code == 404, path
        assert response.json()["error"]["code"] == "NOT_FOUND"


async def test_cursor_pages_cover_every_document_once(
    client: httpx.AsyncClient, session_factory: SessionFactory
) -> None:
    await sample_run(client, session_factory)
    token = await __import__("tests.web.conftest", fromlist=["page_csrf"]).page_csrf(
        client, "/documents/new?mode=text"
    )
    for index in range(3):
        await client.post(
            "/documents/text",
            data={
                "csrf_token": token,
                "title": f"Bài {index}",
                "body": "Câu [1].",
                "references": "[1] A.",
            },
        )
    seen: list[str] = []
    cursor = None
    while True:
        url = "/api/v1/documents?limit=2" + (f"&cursor={cursor}" if cursor else "")
        page = (await client.get(url)).json()
        seen.extend(item["id"] for item in page["items"])
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert len(seen) == len(set(seen)) == 4
