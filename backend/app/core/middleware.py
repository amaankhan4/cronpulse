import logging
import re
import time
import uuid

from fastapi.responses import JSONResponse
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.errors import build_error_content
from app.core.request_context import request_id_var

logger = logging.getLogger("app.access")

_REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_HEARTBEAT_PREFIXES = ("/api/v1/hb/", "/hb/")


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
            duration_ms = round((time.perf_counter() - started) * 1000, 2)
            logger.info(
                "request completed",
                extra={
                    "method": scope.get("method"),
                    "path": _safe_path(scope),
                    "status": status_code,
                    "duration_ms": duration_ms,
                },
            )
            request_id_var.reset(token)
