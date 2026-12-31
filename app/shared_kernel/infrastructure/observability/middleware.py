from __future__ import annotations

import logging
import re
import time
from urllib.parse import parse_qs

from starlette.datastructures import MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.shared_kernel.infrastructure.observability.request_context import (
    REQUEST_ID_HEADER,
    bind_request_context,
    get_actor_email,
    get_company_slug,
    get_request_id,
    sanitize_or_generate_request_id,
)

logger = logging.getLogger("app.http.access")
_error_logger = logging.getLogger("app.http.errors")
_SAFE_COMPANY_SLUG_RE = re.compile(r"\A[a-z0-9][a-z0-9_-]{0,63}\Z")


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


def _validate_company_slug(raw: str | None) -> str | None:
    if not raw:
        return None
    candidate = raw.strip().lower()
    return candidate if _SAFE_COMPANY_SLUG_RE.match(candidate) else None


def _infer_company_slug(scope: Scope) -> str | None:
    header_slug = _validate_company_slug(_extract_header(scope, b"x-company-slug"))
    if header_slug is not None:
        return header_slug

    path = str(scope.get("path", ""))
    prefix = "/api/ws/tenant/"
    if path.startswith(prefix):
        rest = path[len(prefix) :].split("/", 1)[0]
        return _validate_company_slug(rest)
    return None


def _resolve_state_str(scope: Scope, key: str) -> str | None:
    state = scope.get("state")
    if isinstance(state, dict):
        val = state.get(key)
        if isinstance(val, str) and val:
            return val
    return None


class UnhandledExceptionMiddleware:
    """Catch unhandled HTTP exceptions inside CORSMiddleware so 500s keep CORS, security & trace."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        response_started = False

        async def tracking_send(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, receive, tracking_send)
        except Exception:
            if response_started:
                raise
            req_id = get_request_id() or _resolve_state_str(scope, "request_id")
            company_slug = get_company_slug() or _resolve_state_str(scope, "company_slug")
            actor_email = get_actor_email() or _resolve_state_str(scope, "actor_email")
            _error_logger.exception(
                "unhandled_exception",
                extra={
                    "request_id": req_id,
                    "company_slug": company_slug,
                    "actor_email": actor_email,
                    "method": str(scope.get("method", "GET")).upper(),
                    "path": str(scope.get("path", "")),
                },
            )
            headers = {REQUEST_ID_HEADER: req_id} if req_id is not None else {}
            resp = JSONResponse(
                status_code=500,
                content={"detail": "Internal server error", "request_id": req_id},
                headers=headers,
            )
            await resp(scope, receive, send)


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
        state = scope.setdefault("state", {})
        state["request_id"] = request_id
        if company_slug is not None:
            state["company_slug"] = company_slug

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
                effective_slug = get_company_slug() or _resolve_state_str(scope, "company_slug")
                effective_actor = get_actor_email() or _resolve_state_str(scope, "actor_email")
                logger.info(
                    "http_request",
                    extra={
                        "method": method,
                        "path": path,
                        "status_code": status_code,
                        "duration_ms": duration_ms,
                        "request_id": request_id,
                        "company_slug": effective_slug,
                        "actor_email": effective_actor,
                    },
                )
