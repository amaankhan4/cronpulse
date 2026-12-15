from fastapi import APIRouter, Depends

from app.api.deps import validate_origin
from app.api.v1.auth import router as auth_router

api_router = APIRouter(
    prefix="/api/v1",
    dependencies=[Depends(validate_origin)],
)
api_router.include_router(auth_router)
