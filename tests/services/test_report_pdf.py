"""Render báo cáo PDF phía server bằng WeasyPrint (FR-53, chức năng #8)."""

import pypdfium2 as pdfium
import pytest

from citeproof.services.report_pdf import (
    PDF_ORIGIN,
    StaticOnlyFetcher,
    render_pdf,
)


def _pdf_text(data: bytes) -> str:
    pdf = pdfium.PdfDocument(data)
    try:
        return "\n".join(page.get_textpage().get_text_range() for page in pdf)
    finally:
        pdf.close()


async def test_render_pdf_returns_pdf_bytes() -> None:
    data = await render_pdf("<html><body><p>Xin chào</p></body></html>")
    assert data.startswith(b"%PDF-")


async def test_pdf_keeps_vietnamese_text_with_static_fonts() -> None:
    html = (
        '<html><head><link rel="stylesheet" href="/static/css/fonts.css">'
        '<link rel="stylesheet" href="/static/css/report-print.css"></head>'
        "<body><p>Kiểm chứng trích dẫn tiếng Việt: ước lượng độ chính xác</p></body></html>"
    )
    text = _pdf_text(await render_pdf(html))
    assert "Kiểm chứng trích dẫn tiếng Việt: ước lượng độ chính xác" in text


def test_fetcher_serves_static_files() -> None:
    response = StaticOnlyFetcher().fetch(f"{PDF_ORIGIN}/static/css/report-print.css")
    try:
        assert b"print-page" in response.read()
    finally:
        response.close()


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/a.png",
        "http://169.254.169.254/latest/meta-data",
        "file:///etc/passwd",
        f"{PDF_ORIGIN}/static/../../../../etc/passwd",
        f"{PDF_ORIGIN}/static/%2e%2e/%2e%2e/pyproject.toml",
        f"{PDF_ORIGIN}/runs/x/report",
        "data:text/plain,abc",
    ],
)
def test_fetcher_blocks_everything_else(url: str) -> None:
    with pytest.raises(ValueError):
        StaticOnlyFetcher().fetch(url)


async def test_external_image_is_not_fetched() -> None:
    html = '<html><body><img src="https://example.com/x.png"><p>Ổn</p></body></html>'
    assert "Ổn" in _pdf_text(await render_pdf(html))


async def test_pdf_stylesheet_renders_vietnamese_with_system_fonts() -> None:
    html = (
        '<html><head><link rel="stylesheet" href="/static/css/report-print.css">'
        '<link rel="stylesheet" href="/static/css/report-pdf.css"></head>'
        "<body><h1>Báo cáo kiểm tra trích dẫn</h1>"
        "<blockquote>Đoạn nguồn: “mô hình đạt độ chính xác 95,7%”.</blockquote></body></html>"
    )
    text = _pdf_text(await render_pdf(html))
    assert "Báo cáo kiểm tra trích dẫn" in text
    assert "mô hình đạt độ chính xác 95,7%" in text


def test_fetcher_refuses_split_woff2_fonts() -> None:
    """WeasyPrint ghép nhầm glyph giữa các file woff2 chia theo unicode-range cùng một họ."""
    with pytest.raises(ValueError):
        StaticOnlyFetcher().fetch(f"{PDF_ORIGIN}/static/fonts/geist-normal-latin.woff2")


async def test_render_pdf_refuses_when_queue_is_full(monkeypatch: pytest.MonkeyPatch) -> None:
    from citeproof.services import report_pdf

    monkeypatch.setattr(report_pdf, "PDF_MAX_PENDING", 0)
    with pytest.raises(report_pdf.PdfBusyError):
        await render_pdf("<html><body>x</body></html>")
