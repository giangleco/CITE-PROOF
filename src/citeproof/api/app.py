"""FastAPI app: endpoint health, giao diện web và vòng đời engine."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text

from citeproof.core.settings import Settings, get_settings
from citeproof.db.session import make_engine, make_session_factory
from citeproof.storage import make_storage
from citeproof.web import mount_web

logger = logging.getLogger(__name__)

HEALTH_CONNECT_TIMEOUT_SECONDS = 2


def create_app(settings: Settings | None = None) -> FastAPI:
    resolved = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = make_engine(resolved.database_url, connect_timeout=HEALTH_CONNECT_TIMEOUT_SECONDS)
        app.state.engine = engine
        app.state.session_factory = make_session_factory(engine)
        app.state.storage = make_storage(resolved)
        app.state.settings = resolved
        try:
            yield
        finally:
            await engine.dispose()

    # Chỉ công bố schema của REST API; Swagger/ReDoc cần script ngoài mà CSP chặn.
    app = FastAPI(
        title="CiteProof API",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url="/api/v1/openapi.json",
    )

    @app.get("/api/v1/health", include_in_schema=False)
    async def health(request: Request) -> JSONResponse:
        try:
            async with request.app.state.engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
        except Exception as exc:
            # Chỉ log loại lỗi, không log nội dung (có thể chứa DSN/mật khẩu).
            logger.warning(
                "health check: database unavailable",
                extra={"error_type": type(exc).__name__},
            )
            return JSONResponse(
                status_code=503, content={"status": "degraded", "database": "unavailable"}
            )
        return JSONResponse(content={"status": "ok", "database": "ok"})

    from citeproof.api.routes import router as api_router

    app.include_router(api_router)
    mount_web(app, resolved)
    return app
