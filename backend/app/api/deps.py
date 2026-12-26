import hmac
from collections.abc import AsyncIterator
from dataclasses import dataclass
from ipaddress import IPv4Network, IPv6Network, ip_address
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import Depends, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from app.core.config import Settings
from app.core.errors import AppError
from app.core.security import hash_session_token, verify_csrf_token
from app.db.models import AuthSession, User
from app.services.heartbeat_rate_limit import HeartbeatRateLimiter

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "TRACE"})
CSRF_HEADER_NAME = "X-CSRF-Token"
_MAX_SESSION_TOKEN_LENGTH = 512
_MAX_CSRF_TOKEN_LENGTH = 256
_MAX_IP_LENGTH = 64
TrustedProxyNetwork = IPv4Network | IPv6Network


@dataclass(frozen=True, slots=True)
class AuthContext:
    user: User
    auth_session: AuthSession


def get_app_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_heartbeat_rate_limiter(request: Request) -> HeartbeatRateLimiter:
    return request.app.state.heartbeat_rate_limiter


async def get_db(request: Request) -> AsyncIterator[AsyncSession]:
    async with request.app.state.session_factory() as session:
        yield session


async def get_auth_context(
    request: Request,
    db: Annotated[AsyncSession, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> AuthContext:
    token = request.cookies.get(settings.session_cookie_name)
    if not token or len(token) > _MAX_SESSION_TOKEN_LENGTH:
        raise _unauthenticated_error()

    result = await db.execute(
        select(AuthSession)
        .options(joinedload(AuthSession.user))
        .where(
            AuthSession.token_hash == hash_session_token(token),
            AuthSession.revoked_at.is_(None),
            AuthSession.expires_at > func.now(),
        )
    )
    auth_session = result.scalar_one_or_none()
    if auth_session is None:
        raise _unauthenticated_error()

    return AuthContext(user=auth_session.user, auth_session=auth_session)


async def require_csrf(
    request: Request,
    auth: Annotated[AuthContext, Depends(get_auth_context)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> None:
    cookie_token = request.cookies.get(settings.csrf_cookie_name)
    header_token = request.headers.get(CSRF_HEADER_NAME)
    if (
        not cookie_token
        or not header_token
        or len(cookie_token) > _MAX_CSRF_TOKEN_LENGTH
        or len(header_token) > _MAX_CSRF_TOKEN_LENGTH
        or not hmac.compare_digest(cookie_token.encode("utf-8"), header_token.encode("utf-8"))
        or not verify_csrf_token(
            header_token,
            auth.auth_session.id,
            settings.app_secret_key,
        )
    ):
        raise AppError(
            status_code=403,
            code="csrf_failed",
            message="CSRF validation failed.",
        )


def validate_origin(
    request: Request,
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> None:
    if request.method in SAFE_METHODS:
        return

    origin = request.headers.get("origin")
    if origin is not None:
        if origin != settings.allowed_origin:
            raise _origin_error()
        return

    referer = request.headers.get("referer")
    if referer:
        parts = urlsplit(referer)
        referer_origin = f"{parts.scheme}://{parts.netloc}" if parts.netloc else ""
        if referer_origin != settings.allowed_origin:
            raise _origin_error()


def resolve_client_ip(
    peer: str | None,
    forwarded_for: str | None,
    trusted_networks: tuple[TrustedProxyNetwork, ...],
) -> str:
    """Use X-Forwarded-For only when the direct peer is an explicitly trusted proxy."""

    if not peer:
        return "unknown"
    try:
        peer_ip = ip_address(peer)
    except ValueError:
        return peer[:_MAX_IP_LENGTH]

    if not any(peer_ip in network for network in trusted_networks):
        return peer[:_MAX_IP_LENGTH]

    if forwarded_for:
        for candidate in reversed(forwarded_for.split(",")):
            try:
                candidate_ip = ip_address(candidate.strip())
            except ValueError:
                continue
            if not any(candidate_ip in network for network in trusted_networks):
                return str(candidate_ip)[:_MAX_IP_LENGTH]

    return str(peer_ip)[:_MAX_IP_LENGTH]


def get_client_ip(
    request: Request,
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> str:
    peer = request.client.host if request.client is not None else None
    return resolve_client_ip(
        peer,
        request.headers.get("x-forwarded-for"),
        settings.trusted_proxy_networks,
    )


def _unauthenticated_error() -> AppError:
    return AppError(
        status_code=401,
        code="unauthenticated",
        message="Authentication required.",
    )


def _origin_error() -> AppError:
    return AppError(
        status_code=403,
        code="origin_not_allowed",
        message="Request origin is not allowed.",
    )
