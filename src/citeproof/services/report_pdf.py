"""Render báo cáo PDF phía server bằng WeasyPrint (FR-53, chức năng #8).

Đầu vào là HTML của bản in (`pages/report_print.html`), nên PDF luôn cùng nội dung với bản
`.html`. Template dùng đường dẫn tuyệt đối `/static/...`; HTML được render với `base_url` là
một origin nội bộ (`PDF_ORIGIN`) và `StaticOnlyFetcher` chỉ trả file nằm trong `web/static`
(CSS, font). Mọi URL khác (http(s) bên ngoài, `file:`, `data:`, thoát khỏi thư mục) bị từ
chối: báo cáo chứa URL do người dùng nhập, WeasyPrint không được gọi mạng hay đọc file khác.

Render tốn CPU (vài giây cho báo cáo dài), chạy trong `asyncio.to_thread` với tối đa
`PDF_CONCURRENCY` bản cùng lúc để không chặn vòng lặp sự kiện của web.
"""

import asyncio
import logging
import mimetypes
from pathlib import Path
from urllib.parse import unquote, urlsplit

import weasyprint
from weasyprint.urls import URLFetcher, URLFetcherResponse

import citeproof

STATIC_ROOT = (Path(citeproof.__file__).parent / "web" / "static").resolve()
# Origin giả chỉ dùng để phân giải `/static/...` trong lúc render; không bao giờ được gọi mạng.
PDF_ORIGIN = "http://citeproof-pdf.invalid"
PDF_CONCURRENCY = 2
_STATIC_PREFIX = "/static/"
# Font web chia nhỏ theo `unicode-range` (latin / latin-ext / vietnamese cùng một họ): WeasyPrint
# ghép nhầm glyph giữa các file, chữ tiếng Việt in ra sai. Bản PDF dùng font hệ thống
# (`report-pdf.css`, DejaVu có trong image); chặn các file này để không bao giờ dùng nhầm.
_BLOCKED_PREFIX = "fonts/"
_semaphore: asyncio.Semaphore | None = None

# WeasyPrint ghi cảnh báo kèm URL (có thể là URL người dùng nhập) khi bỏ qua tài nguyên.
logging.getLogger("weasyprint").setLevel(logging.ERROR)


class StaticOnlyFetcher(URLFetcher):  # type: ignore[misc]  # weasyprint không có kiểu
    """Chỉ phục vụ file tĩnh của ứng dụng; mọi URL khác → `ValueError` (WeasyPrint bỏ qua)."""

    def __init__(self) -> None:
        super().__init__(allowed_protocols=("http",), allow_redirects=False)

    def fetch(self, url: str, headers: object = None) -> URLFetcherResponse:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin != PDF_ORIGIN or not parts.path.startswith(_STATIC_PREFIX):
            raise ValueError("tài nguyên ngoài thư mục tĩnh bị chặn")
        relative = unquote(parts.path[len(_STATIC_PREFIX) :])
        if relative.startswith(_BLOCKED_PREFIX):
            raise ValueError("font web chia nhỏ không dùng cho PDF")
        path = (STATIC_ROOT / relative).resolve()
        if not path.is_relative_to(STATIC_ROOT) or not path.is_file():
            raise ValueError("tài nguyên ngoài thư mục tĩnh bị chặn")
        mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        return URLFetcherResponse(url, path.read_bytes(), {"Content-Type": mime})


def _render(html: str) -> bytes:
    document = weasyprint.HTML(
        string=html, base_url=f"{PDF_ORIGIN}/", url_fetcher=StaticOnlyFetcher()
    )
    pdf: bytes = document.write_pdf()
    return pdf


async def render_pdf(html: str) -> bytes:
    """PDF của `html` (bản in); tối đa `PDF_CONCURRENCY` lần render cùng lúc."""
    global _semaphore
    if _semaphore is None:
        _semaphore = asyncio.Semaphore(PDF_CONCURRENCY)
    async with _semaphore:
        return await asyncio.to_thread(_render, html)
