from fastapi import APIRouter
from .auth import router as auth_router
from .squads import router as squads_router
from .messages import router as messages_router
from .agents import router as agents_router
from .storage import router as storage_router
from .integrations import router as integrations_router, mcp_exec_router

api_v1_router = APIRouter(prefix="/api/v1")
api_v1_router.include_router(auth_router)
api_v1_router.include_router(squads_router)
api_v1_router.include_router(messages_router)
api_v1_router.include_router(agents_router)
api_v1_router.include_router(storage_router)
api_v1_router.include_router(integrations_router)
api_v1_router.include_router(mcp_exec_router)

__all__ = ["api_v1_router"]
