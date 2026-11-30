"""Render báo cáo PDF phía server bằng WeasyPrint (FR-53, chức năng #8).

Đầu vào là HTML của bản in (`pages/report_print.html`), nên PDF luôn cùng nội dung với bản
`.html`. Template dùng đường dẫn tuyệt đối `/static/...`; HTML được render với `base_url` là
một origin nội bộ (`PDF_ORIGIN`) và `StaticOnlyFetcher` chỉ trả file nằm trong `web/static`
(CSS, font). Mọi URL khác (http(s) bên ngoài, `file:`, `data:`, thoát khỏi thư mục) bị từ
chối: báo cáo chứa URL do người dùng nhập, WeasyPrint không được gọi mạng hay đọc file khác.

Render tốn CPU và bộ nhớ (vài giây, vài trăm MB cho báo cáo dài), chạy trong một thread pool
riêng `PDF_CONCURRENCY` luồng; tối đa `PDF_MAX_PENDING` yêu cầu được nhận (đang render hoặc chờ),
quá thì `PdfBusyError` (route trả 503) thay vì để yêu cầu xếp hàng vô hạn. Lời gọi bị hủy khi
chưa tới lượt thì bị bỏ khỏi hàng đợi của pool.
"""

import asyncio
import logging
import mimetypes
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import unquote, urlsplit

import weasyprint
from weasyprint.urls import URLFetcher, URLFetcherResponse

import citeproof

STATIC_ROOT = (Path(citeproof.__file__).parent / "web" / "static").resolve()
# Origin giả chỉ dùng để phân giải `/static/...` trong lúc render; không bao giờ được gọi mạng.
PDF_ORIGIN = "http://citeproof-pdf.invalid"
PDF_CONCURRENCY = 2
# Số yêu cầu PDF tối đa được nhận cùng lúc (đang render + đang chờ một luồng).
PDF_MAX_PENDING = 4
_STATIC_PREFIX = "/static/"
# Font web chia nhỏ theo `unicode-range` (latin / latin-ext / vietnamese cùng một họ): WeasyPrint
# ghép nhầm glyph giữa các file, chữ tiếng Việt in ra sai. Bản PDF dùng font hệ thống
# (`report-pdf.css`, DejaVu có trong image); chặn các file này để không bao giờ dùng nhầm.
_BLOCKED_PREFIX = "fonts/"
_executor = ThreadPoolExecutor(max_workers=PDF_CONCURRENCY, thread_name_prefix="pdf")
_pending = 0

# Thông điệp của WeasyPrint có thể chứa URL (người dùng nhập); `JsonFormatter` chỉ in tên logger
# với logger bên thứ ba, còn mức ERROR ở đây bớt nhiễu cảnh báo CSS/tài nguyên bị chặn.
logging.getLogger("weasyprint").setLevel(logging.ERROR)


class PdfBusyError(Exception):
    """Đã đủ `PDF_MAX_PENDING` yêu cầu PDF đang xử lý; thử lại sau."""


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
    """PDF của `html` (bản in); `PdfBusyError` khi đã có `PDF_MAX_PENDING` yêu cầu."""
    global _pending
    if _pending >= PDF_MAX_PENDING:
        raise PdfBusyError()
    _pending += 1
    try:
        return await asyncio.get_running_loop().run_in_executor(_executor, _render, html)
    finally:
        _pending -= 1
