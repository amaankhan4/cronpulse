from typing import Annotated

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    AuthContext,
    get_app_settings,
    get_auth_context,
    get_client_ip,
    get_db,
    require_csrf,
)
from app.core.config import Settings
from app.core.security import create_csrf_token
from app.db.models import AuthSession
from app.schemas.auth import (
    ForgotPasswordRequest,
    LoginRequest,
    PasswordResetRequested,
    RegisterRequest,
    ResetPasswordRequest,
    UserRead,
)
from app.services.auth import login_user, register_user, revoke_session
from app.services.password_reset import confirm_password_reset, request_password_reset

router = APIRouter(prefix="/auth", tags=["auth"])

_GENERIC_RESET_MESSAGE = (
    "If an account exists for that email, password reset instructions have been sent."
)

DbSession = Annotated[AsyncSession, Depends(get_db)]
AppSettings = Annotated[Settings, Depends(get_app_settings)]
CurrentAuth = Annotated[AuthContext, Depends(get_auth_context)]
CsrfProtected = Annotated[None, Depends(require_csrf)]


def _set_auth_cookies(
    response: Response,
    settings: Settings,
    auth_session: AuthSession,
    session_token: str,
) -> None:
    max_age = settings.session_ttl_seconds
    response.set_cookie(
        key=settings.session_cookie_name,
        value=session_token,
        max_age=max_age,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        path="/",
    )
    response.set_cookie(
        key=settings.csrf_cookie_name,
        value=create_csrf_token(auth_session.id, settings.app_secret_key),
        max_age=max_age,
        httponly=False,
        secure=settings.cookie_secure,
        samesite="lax",
        path="/",
    )


def _clear_auth_cookies(response: Response, settings: Settings) -> None:
    for name, httponly in (
        (settings.session_cookie_name, True),
        (settings.csrf_cookie_name, False),
    ):
        response.delete_cookie(
            key=name,
            path="/",
            secure=settings.cookie_secure,
            httponly=httponly,
            samesite="lax",
        )


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


@router.post(
    "/register",
    status_code=status.HTTP_201_CREATED,
    response_model=UserRead,
    summary="Create an account and start a session",
)
async def register(
    payload: RegisterRequest,
    response: Response,
    db: DbSession,
    settings: AppSettings,
    client_ip: Annotated[str, Depends(get_client_ip)],
) -> UserRead:
    user, auth_session, session_token = await register_user(
        db,
        settings,
        email=payload.email,
        password=payload.password,
        client_ip=client_ip,
    )
    _set_auth_cookies(response, settings, auth_session, session_token)
    _no_store(response)
    return UserRead.model_validate(user)


@router.post(
    "/login",
    response_model=UserRead,
    summary="Authenticate and start a new session",
)
async def login(
    payload: LoginRequest,
    response: Response,
    db: DbSession,
    settings: AppSettings,
    client_ip: Annotated[str, Depends(get_client_ip)],
) -> UserRead:
    user, auth_session, session_token = await login_user(
        db,
        settings,
        email=payload.email,
        password=payload.password,
        client_ip=client_ip,
    )
    _set_auth_cookies(response, settings, auth_session, session_token)
    _no_store(response)
    return UserRead.model_validate(user)


@router.post(
    "/forgot-password",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=PasswordResetRequested,
    summary="Request a password reset email",
)
async def forgot_password(
    payload: ForgotPasswordRequest,
    response: Response,
    db: DbSession,
    settings: AppSettings,
    client_ip: Annotated[str, Depends(get_client_ip)],
) -> PasswordResetRequested:
    await request_password_reset(
        db,
        settings,
        email=payload.email,
        client_ip=client_ip,
    )
    _no_store(response)
    return PasswordResetRequested(message=_GENERIC_RESET_MESSAGE)


@router.post(
    "/reset-password",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Set a new password using a reset token",
)
async def reset_password(
    payload: ResetPasswordRequest,
    db: DbSession,
    settings: AppSettings,
    client_ip: Annotated[str, Depends(get_client_ip)],
) -> Response:
    await confirm_password_reset(
        db,
        settings,
        token=payload.token,
        new_password=payload.password,
        client_ip=client_ip,
    )
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    _clear_auth_cookies(response, settings)
    _no_store(response)
    return response


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Revoke the current session",
)
async def logout(
    auth: CurrentAuth,
    _csrf: CsrfProtected,
    db: DbSession,
    settings: AppSettings,
) -> Response:
    await revoke_session(db, auth.auth_session)
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    _clear_auth_cookies(response, settings)
    _no_store(response)
    return response


@router.get(
    "/me",
    response_model=UserRead,
    summary="Return the currently authenticated user",
)
async def me(auth: CurrentAuth, response: Response) -> UserRead:
    _no_store(response)
    return UserRead.model_validate(auth.user)
