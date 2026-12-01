"""Danh sách router của giao diện web; `mount_web` gắn tất cả."""

from fastapi import APIRouter

from citeproof.web.routes import account, admin, auth, dev, documents, password, report, runs

ROUTERS: list[APIRouter] = [
    auth.router,
    documents.router,
    runs.router,
    report.router,
    account.router,
    admin.router,
    password.router,
    dev.router,
]
