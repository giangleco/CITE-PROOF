"""REST API JSON `/api/v1` (chức năng #10, `09` §4.3), song song với giao diện HTML."""

from fastapi import APIRouter

from citeproof.api.routes import actions, me, runs

router = APIRouter(prefix="/api/v1")
router.include_router(me.router)
router.include_router(runs.router)
router.include_router(actions.router)

__all__ = ["router"]
