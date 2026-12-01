"""REST API dùng chung client và cấu hình test với giao diện web."""

from tests.web.conftest import client, web_settings

__all__ = ["client", "web_settings"]
