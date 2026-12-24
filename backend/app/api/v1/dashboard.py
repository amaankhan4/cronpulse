from typing import Annotated

from fastapi import APIRouter, Depends, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AuthContext, get_auth_context, get_db
from app.schemas.dashboard import DashboardSummary
from app.services.dashboard import get_dashboard_summary

router = APIRouter(prefix="/dashboard", tags=["dashboard"])

DbSession = Annotated[AsyncSession, Depends(get_db)]
CurrentAuth = Annotated[AuthContext, Depends(get_auth_context)]


@router.get(
    "/summary",
    response_model=DashboardSummary,
    summary="Get monitor counts, open incidents, and recent executions",
)
async def read_dashboard_summary(
    response: Response,
    auth: CurrentAuth,
    db: DbSession,
) -> DashboardSummary:
    result = await get_dashboard_summary(db, user_id=auth.user.id)
    response.headers["Cache-Control"] = "no-store"
    return result
