import logging
import re
import time
import uuid

from fastapi.responses import JSONResponse
from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.config import Settings
from app.core.errors import build_error_content
from app.core.metrics import record_http_request
from app.core.request_context import request_id_var

logger = logging.getLogger("app.access")

_REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_HEARTBEAT_PREFIXES = ("/api/v1/hb/", "/hb/")
_DOCUMENTATION_PATHS = ("/docs", "/redoc", "/openapi.json")


def _new_request_id() -> str:
    return uuid.uuid4().hex


def _request_id_from_scope(scope: Scope) -> str:
    for name, value in scope.get("headers", []):
        if name == b"x-request-id":
            try:
                candidate = value.decode("ascii")
            except UnicodeDecodeError:
                break
            if _REQUEST_ID_PATTERN.fullmatch(candidate):
                return candidate
            break
    return _new_request_id()


def _safe_path(scope: Scope) -> str:
    route = scope.get("route")
    route_path = getattr(route, "path", None)
    if isinstance(route_path, str):
        return route_path

    path = str(scope.get("path", ""))
    if path.startswith(_HEARTBEAT_PREFIXES):
        return "<heartbeat-path-redacted>"
    return path


class RequestContextMiddleware:
    """Attach a request ID, return it in the response, and emit safe access logs."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = _request_id_from_scope(scope)
        token = request_id_var.set(request_id)
        started = time.perf_counter()
        status_code = 500
        response_started = False

        async def send_wrapper(message: Message) -> None:
            nonlocal status_code, response_started
            if message["type"] == "http.response.start":
                status_code = int(message["status"])
                response_started = True
                headers = MutableHeaders(scope=message)
                headers["X-Request-ID"] = request_id
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        except Exception as exc:
            # Starlette's outermost error handler would otherwise generate a response
            # after this middleware resets the request context, losing the request ID.
            logger.exception(
                "unhandled exception",
                extra={
                    "method": scope.get("method"),
                    "path": _safe_path(scope),
                    "exception_type": type(exc).__name__,
                },
            )
            if response_started:
                raise
            response = JSONResponse(
                status_code=500,
                content=build_error_content(
                    code="internal_error",
                    message="An unexpected error occurred.",
                ),
                headers={"Cache-Control": "no-store"},
            )
            await response(scope, receive, send_wrapper)
        finally:
            elapsed = max(time.perf_counter() - started, 0.0)
            duration_ms = round(elapsed * 1000, 2)
            method = str(scope.get("method", ""))
            route = scope.get("route")
            route_path = getattr(route, "path", None)
            safe_metric_route = route_path if isinstance(route_path, str) else "unmatched"
            record_http_request(
                method=method,
                route=safe_metric_route,
                status=status_code,
                duration_seconds=elapsed,
            )
            logger.info(
                "request completed",
                extra={
                    "method": method,
                    "path": _safe_path(scope),
                    "status": status_code,
                    "duration_ms": duration_ms,
                },
            )
            request_id_var.reset(token)


class BodySizeLimitMiddleware:
    """Reject request bodies over the configured cap before route handling.

    The body is buffered only when one is present, up to ``max_bytes``. CronPulse's
    API bodies are small JSON documents, so this safely covers clients that send a
    misleading Content-Length or use chunked transfer encoding.
    """

    def __init__(self, app: ASGIApp, *, max_bytes: int) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        content_length = headers.get("content-length")
        has_transfer_encoding = headers.get("transfer-encoding") is not None

        if content_length is not None:
            try:
                declared_length = int(content_length)
            except ValueError:
                await self._reject(
                    scope,
                    receive,
                    send,
                    status_code=400,
                    code="invalid_request",
                    message="Invalid Content-Length header.",
                )
                return
            if declared_length > self.max_bytes:
                await self._reject(scope, receive, send)
                return
            if declared_length == 0 and not has_transfer_encoding:
                await self.app(scope, receive, send)
                return
        elif not has_transfer_encoding:
            await self.app(scope, receive, send)
            return

        body = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            chunk = message.get("body", b"")
            if len(body) + len(chunk) > self.max_bytes:
                await self._reject(scope, receive, send)
                return
            body.extend(chunk)
            if not message.get("more_body", False):
                break

        replayed = False

        async def replay_receive() -> Message:
            nonlocal replayed
            if replayed:
                return {"type": "http.disconnect"}
            replayed = True
            return {
                "type": "http.request",
                "body": bytes(body),
                "more_body": False,
            }

        await self.app(scope, replay_receive, send)

    async def _reject(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
        *,
        status_code: int = 413,
        code: str = "request_too_large",
        message: str = "Request body is too large.",
    ) -> None:
        response = JSONResponse(
            status_code=status_code,
            content=build_error_content(code=code, message=message),
            headers={"Cache-Control": "no-store"},
        )
        await response(scope, receive, send)


class SecurityHeadersMiddleware:
    """Apply defensive response headers for browser-facing API responses."""

    def __init__(self, app: ASGIApp, *, settings: Settings) -> None:
        self.app = app
        self.settings = settings

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = str(scope.get("path", ""))
        documentation_request = path.startswith(_DOCUMENTATION_PATHS)

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers.setdefault("X-Content-Type-Options", "nosniff")
                headers.setdefault("X-Frame-Options", "DENY")
                headers.setdefault("Referrer-Policy", "no-referrer")
                headers.setdefault(
                    "Permissions-Policy",
                    "camera=(), microphone=(), geolocation=()",
                )
                headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
                if not documentation_request:
                    headers.setdefault(
                        "Content-Security-Policy",
                        "default-src 'none'; frame-ancestors 'none'; "
                        "base-uri 'none'; form-action 'none'",
                    )
                if self.settings.app_env == "production":
                    headers.setdefault(
                        "Strict-Transport-Security",
                        "max-age=31536000; includeSubDomains",
                    )
            await send(message)

        await self.app(scope, receive, send_wrapper)
