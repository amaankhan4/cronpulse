from fastapi import APIRouter, Depends

from app.api.deps import validate_origin
from app.api.v1.auth import router as auth_router
from app.api.v1.heartbeats import router as heartbeats_router
from app.api.v1.monitors import router as monitors_router

api_router = APIRouter(
    prefix="/api/v1",
    dependencies=[Depends(validate_origin)],
)
api_router.include_router(auth_router)
api_router.include_router(monitors_router)
api_router.include_router(heartbeats_router)
