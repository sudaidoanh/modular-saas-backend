from __future__ import annotations

import logging
import time
from urllib.parse import parse_qs

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.shared_kernel.infrastructure.observability.request_context import (
    REQUEST_ID_HEADER,
    bind_request_context,
    get_company_slug,
    sanitize_or_generate_request_id,
)

logger = logging.getLogger("app.http.access")


def _extract_header(scope: Scope, target_name: bytes) -> str | None:
    headers: list[tuple[bytes, bytes]] = list(scope.get("headers", []))
    for raw_name, raw_value in headers:
        if raw_name.lower() == target_name:
            try:
                return raw_value.decode("latin-1")
            except UnicodeDecodeError:
                return None
    return None


def _extract_query_param(scope: Scope, name: str) -> str | None:
    raw_qs = scope.get("query_string", b"")
    if not raw_qs:
        return None
    try:
        parsed = parse_qs(raw_qs.decode("latin-1"), keep_blank_values=False)
    except UnicodeDecodeError:
        return None
    values = parsed.get(name)
    return values[0] if values else None


def _infer_company_slug(scope: Scope) -> str | None:
    header_slug = _extract_header(scope, b"x-company-slug")
    if header_slug and header_slug.strip():
        return header_slug.strip().lower()

    path = str(scope.get("path", ""))
    prefix = "/api/ws/tenant/"
    if path.startswith(prefix):
        rest = path[len(prefix) :].split("/", 1)[0].strip().lower()
        if rest:
            return rest
    return None


class RequestIdMiddleware:
    """Pure ASGI middleware propagating X-Request-ID across HTTP and WebSocket scopes."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        scope_type = scope.get("type")
        if scope_type not in {"http", "websocket"}:
            await self.app(scope, receive, send)
            return

        raw_req_id = _extract_header(scope, b"x-request-id")
        if raw_req_id is None and scope_type == "websocket":
            raw_req_id = _extract_query_param(scope, "request_id")

        request_id = sanitize_or_generate_request_id(raw_req_id)
        company_slug = _infer_company_slug(scope)
        scope.setdefault("state", {})["request_id"] = request_id

        with bind_request_context(request_id=request_id, company_slug=company_slug):
            if scope_type == "websocket":
                await self.app(scope, receive, send)
                return

            start = time.perf_counter()
            status_code = 500
            method = str(scope.get("method", "GET")).upper()
            path = str(scope.get("path", ""))

            async def send_with_request_id(message: Message) -> None:
                nonlocal status_code
                if message["type"] == "http.response.start":
                    status_code = int(message.get("status", 500))
                    headers = MutableHeaders(scope=message)
                    headers[REQUEST_ID_HEADER] = request_id
                await send(message)

            try:
                await self.app(scope, receive, send_with_request_id)
            finally:
                duration_ms = round((time.perf_counter() - start) * 1000.0, 2)
                logger.info(
                    "http_request",
                    extra={
                        "method": method,
                        "path": path,
                        "status_code": status_code,
                        "duration_ms": duration_ms,
                        "request_id": request_id,
                        "company_slug": get_company_slug(),
                    },
                )
