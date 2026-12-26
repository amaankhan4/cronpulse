"""Minimal internal HTTP server exposing Prometheus text metrics.

The server binds to the dedicated metrics port, which Compose never publishes.
It intentionally supports only `GET /metrics` and `HEAD /metrics`.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from contextlib import suppress

logger = logging.getLogger("app.metrics")

_MAX_REQUEST_HEADER_BYTES = 8_192
_MAX_HEADER_LINES = 64
_REQUEST_TIMEOUT_SECONDS = 5.0
_CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"


class MetricsServer:
    """Small asyncio HTTP/1.1 server for Prometheus scraping."""

    def __init__(
        self,
        *,
        host: str,
        port: int,
        render: Callable[[], str],
    ) -> None:
        self.host = host
        self.port = port
        self._render = render
        self._server: asyncio.Server | None = None
        self.bound_port: int | None = None

    async def start(self) -> None:
        if self._server is not None:
            return
        self._server = await asyncio.start_server(self._handle, self.host, self.port)
        sockets = self._server.sockets or []
        if sockets:
            self.bound_port = int(sockets[0].getsockname()[1])
        else:
            self.bound_port = self.port

    async def stop(self) -> None:
        if self._server is None:
            return
        server = self._server
        self._server = None
        self.bound_port = None
        server.close()
        await server.wait_closed()

    async def _handle(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        try:
            request_line = await asyncio.wait_for(
                reader.readline(),
                timeout=_REQUEST_TIMEOUT_SECONDS,
            )
            if not request_line or len(request_line) > _MAX_REQUEST_HEADER_BYTES:
                await self._respond(writer, 400, b"Bad Request\n", "text/plain; charset=utf-8")
                return
            header_bytes = len(request_line)
            for _ in range(_MAX_HEADER_LINES):
                line = await asyncio.wait_for(
                    reader.readline(),
                    timeout=_REQUEST_TIMEOUT_SECONDS,
                )
                if line in (b"\r\n", b"\n", b""):
                    break
                header_bytes += len(line)
                if header_bytes > _MAX_REQUEST_HEADER_BYTES:
                    await self._respond(writer, 431, b"Request Header Fields Too Large\n")
                    return
            else:
                await self._respond(writer, 431, b"Request Header Fields Too Large\n")
                return

            try:
                request_text = request_line.decode("latin-1").strip()
                method, target, _version = request_text.split(" ", 2)
            except ValueError:
                await self._respond(writer, 400, b"Bad Request\n")
                return

            path = target.split("?", 1)[0]
            if path != "/metrics":
                await self._respond(writer, 404, b"Not Found\n")
                return
            if method not in ("GET", "HEAD"):
                await self._respond(
                    writer,
                    405,
                    b"Method Not Allowed\n",
                    extra_headers=("Allow: GET, HEAD",),
                )
                return

            body = self._render().encode("utf-8")
            if method == "HEAD":
                await self._respond(writer, 200, b"", content_type=_CONTENT_TYPE, length=len(body))
            else:
                await self._respond(writer, 200, body, content_type=_CONTENT_TYPE)
        except TimeoutError, ConnectionError, asyncio.IncompleteReadError:
            pass
        except Exception as exc:  # noqa: BLE001 - never crash the host process
            logger.warning(
                "metrics request failed",
                extra={"exception_type": type(exc).__name__},
            )
            with suppress(Exception):
                await self._respond(writer, 500, b"Internal Server Error\n")
        finally:
            with suppress(Exception):
                writer.close()
                await writer.wait_closed()

    @staticmethod
    async def _respond(
        writer: asyncio.StreamWriter,
        status: int,
        body: bytes,
        content_type: str = "text/plain; charset=utf-8",
        *,
        length: int | None = None,
        extra_headers: tuple[str, ...] = (),
    ) -> None:
        reason = {
            200: "OK",
            400: "Bad Request",
            404: "Not Found",
            405: "Method Not Allowed",
            431: "Request Header Fields Too Large",
            500: "Internal Server Error",
        }.get(status, "Error")
        content_length = len(body) if length is None else length
        headers = [
            f"HTTP/1.1 {status} {reason}",
            f"Content-Type: {content_type}",
            f"Content-Length: {content_length}",
            "Connection: close",
            "Cache-Control: no-store",
            *extra_headers,
            "",
            "",
        ]
        writer.write("\r\n".join(headers).encode("ascii") + body)
        await writer.drain()
