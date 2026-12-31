from __future__ import annotations

import ipaddress
import logging
import re
import time
import uuid

from starlette.datastructures import MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.shared_kernel.infrastructure.config import get_settings
from app.shared_kernel.infrastructure.observability.request_context import (
    REQUEST_ID_HEADER,
    SAFE_REQUEST_ID_RE,
    bind_request_context,
    get_actor_email,
    get_company_slug,
    get_request_id,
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


def _is_trusted_gateway_peer(scope: Scope, trusted_spec: str) -> bool:
    """Return True iff the ASGI peer address matches an allowlisted gateway IP/CIDR."""
    client = scope.get("client")
    if not isinstance(client, (tuple, list)) or len(client) < 1:
        return False
    raw_host = client[0]
    if not isinstance(raw_host, str) or not raw_host.strip():
        return False
    peer_host = raw_host.strip().lower()

    tokens = [tok.strip() for tok in trusted_spec.split(",") if tok.strip()]
    if not tokens:
        return False

    for token in tokens:
        if token == "*":
            return True
        if token.lower() == "testclient" and peer_host == "testclient":
            return True

    try:
        peer_ip = ipaddress.ip_address(peer_host)
    except ValueError:
        return False

    candidate_ips: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = [peer_ip]
    if isinstance(peer_ip, ipaddress.IPv6Address) and peer_ip.ipv4_mapped is not None:
        candidate_ips.append(peer_ip.ipv4_mapped)

    for token in tokens:
        if token.lower() == "testclient":
            continue
        try:
            network = ipaddress.ip_network(token, strict=False)
        except ValueError:
            continue
        for candidate in candidate_ips:
            if candidate.version == network.version and candidate in network:
                return True

    return False


def _extract_gateway_request_id(scope: Scope, header_spec: str) -> str | None:
    """Extract the first valid sanitized request ID from priority-ordered gateway headers."""
    header_names = [h.strip().lower() for h in header_spec.split(",") if h.strip()]
    for header_name in header_names:
        try:
            header_bytes = header_name.encode("ascii")
        except UnicodeEncodeError:
            continue
        raw = _extract_header(scope, header_bytes)
        if raw is None:
            continue
        candidate = raw.strip()
        if header_name == "x-amzn-trace-id":
            for segment in candidate.split(";"):
                part = segment.strip()
                if part.lower().startswith("root="):
                    candidate = part.split("=", 1)[1].strip()
                    break
        if SAFE_REQUEST_ID_RE.match(candidate):
            return candidate
    return None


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
    """Pure ASGI middleware extracting Gateway-owned request IDs (fail-closed) or minting UUID4."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        trust_gateway_request_id: bool | None = None,
        trusted_gateway_ips: str | None = None,
        gateway_request_id_headers: str | None = None,
    ) -> None:
        self.app = app
        self._trust_gateway_request_id = trust_gateway_request_id
        self._trusted_gateway_ips = trusted_gateway_ips
        self._gateway_request_id_headers = gateway_request_id_headers

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        scope_type = scope.get("type")
        if scope_type not in {"http", "websocket"}:
            await self.app(scope, receive, send)
            return

        settings = get_settings()
        trust_enabled = (
            self._trust_gateway_request_id
            if self._trust_gateway_request_id is not None
            else settings.trust_gateway_request_id
        )
        trusted_ips = (
            self._trusted_gateway_ips
            if self._trusted_gateway_ips is not None
            else settings.trusted_gateway_ips
        )
        header_spec = (
            self._gateway_request_id_headers
            if self._gateway_request_id_headers is not None
            else settings.gateway_request_id_headers
        )

        gateway_id: str | None = None
        if trust_enabled and _is_trusted_gateway_peer(scope, trusted_ips):
            gateway_id = _extract_gateway_request_id(scope, header_spec)

        if gateway_id is not None:
            request_id = gateway_id
            request_id_source = "gateway"
        else:
            request_id = str(uuid.uuid4())
            request_id_source = "generated"

        company_slug = _infer_company_slug(scope)
        state = scope.setdefault("state", {})
        state["request_id"] = request_id
        state["request_id_source"] = request_id_source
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
                        "request_id_source": request_id_source,
                        "company_slug": effective_slug,
                        "actor_email": effective_actor,
                    },
                )
