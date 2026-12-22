from typing import Annotated

from fastapi import APIRouter, Depends, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    AuthContext,
    get_app_settings,
    get_auth_context,
    get_db,
    require_csrf,
)
from app.core.config import Settings
from app.schemas.settings import NotificationSettingsRead, NotificationSettingsUpdate
from app.services.notification_settings import (
    get_notification_settings,
    update_notification_settings,
)

router = APIRouter(prefix="/settings", tags=["settings"])

DbSession = Annotated[AsyncSession, Depends(get_db)]
AppSettings = Annotated[Settings, Depends(get_app_settings)]
CurrentAuth = Annotated[AuthContext, Depends(get_auth_context)]
CsrfProtected = Annotated[None, Depends(require_csrf)]


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


@router.get(
    "/notifications",
    response_model=NotificationSettingsRead,
    summary="Get notification settings and per-monitor alert toggles",
)
async def read_notification_settings(
    response: Response,
    auth: CurrentAuth,
    db: DbSession,
    settings: AppSettings,
) -> NotificationSettingsRead:
    result = await get_notification_settings(db, settings, user=auth.user)
    _no_store(response)
    return result


@router.patch(
    "/notifications",
    response_model=NotificationSettingsRead,
    summary="Update notification alert toggles",
)
async def patch_notification_settings(
    payload: NotificationSettingsUpdate,
    response: Response,
    auth: CurrentAuth,
    _csrf: CsrfProtected,
    db: DbSession,
    settings: AppSettings,
) -> NotificationSettingsRead:
    result = await update_notification_settings(
        db,
        settings,
        user=auth.user,
        payload=payload,
    )
    _no_store(response)
    return result
