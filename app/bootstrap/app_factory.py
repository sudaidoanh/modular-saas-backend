from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import UUID

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.datastructures import MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.bootstrap.seed import bootstrap_and_seed
from app.modules.accounting.presentation.router import router as accounting_router
from app.modules.async_jobs.presentation.router import router as async_jobs_router
from app.modules.blog.presentation.router import router as blog_router
from app.modules.commerce.presentation.router import router as commerce_router
from app.modules.hrm.presentation.router import router as hrm_router
from app.modules.inventory.presentation.router import router as inventory_router
from app.modules.lookup.presentation.router import router as lookup_router
from app.organization.audit import public as audit_public
from app.organization.audit.presentation.router import router as audit_router
from app.organization.audit.presentation.ws_router import router as audit_ws_router
from app.organization.branches.presentation.router import router as branches_router
from app.organization.customer_portal.presentation.router import router as customer_portal_router
from app.organization.identity import public as identity_public
from app.organization.identity.presentation.router import router as identity_router
from app.organization.isolation.presentation.router import router as isolation_router
from app.organization.kanban.presentation.router import router as kanban_router
from app.organization.maintenance.presentation.router import router as maintenance_router
from app.organization.messaging.presentation.router import router as messaging_router
from app.organization.workspace.presentation.router import router as workspace_router
from app.platform.companies import public as companies_public
from app.platform.presentation.router import router as platform_router
from app.platform.presentation.ws_router import router as platform_ws_router
from app.platform.support.presentation.router import router as platform_support_router
from app.shared_kernel.domain.gateway_registry import (
    register_company_context_resolver,
    register_outbox_runtime_port,
    register_principal_lookup_port,
)
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext
from app.shared_kernel.infrastructure.config import get_settings, validate_production_security
from app.shared_kernel.infrastructure.observability.logging_config import configure_logging
from app.shared_kernel.infrastructure.observability.middleware import (
    RequestIdMiddleware,
    UnhandledExceptionMiddleware,
)
from app.shared_kernel.infrastructure.observability.request_context import get_request_id
from app.shared_kernel.infrastructure.realtime.dynamic_outbox_queue import dynamic_outbox_queue
from app.shared_kernel.infrastructure.realtime.ws_hub import notification_hub
from app.shared_kernel.presentation.exception_handlers import register_exception_handlers

_NO_STORE_PREFIXES = (
    "/api/admin",
    "/api/platform",
    "/api/auth",
    "/api/public/customer",
)

_CORS_ALLOW_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]
_CORS_ALLOW_HEADERS = [
    "Authorization",
    "Content-Type",
    "X-Company-Slug",
    "X-Auth-Realm",
    "Idempotency-Key",
    "X-Sandbox-Signature",
    "X-Customer-Token",
]
_CORS_EXPOSE_HEADERS = ["X-Total-Count", "Idempotency-Replayed", "X-Request-ID"]


_BODY_METHODS = frozenset({"POST", "PUT", "PATCH"})


class SecurityHeadersMiddleware:
    """Attach baseline OWASP security headers on every HTTP response."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = str(scope.get("path", ""))
        sensitive = any(
            path == prefix or path.startswith(f"{prefix}/") for prefix in _NO_STORE_PREFIXES
        )

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["X-Content-Type-Options"] = "nosniff"
                headers["X-Frame-Options"] = "DENY"
                headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
                headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
                if sensitive:
                    headers["Cache-Control"] = "no-store"
            await send(message)

        await self.app(scope, receive, send_with_headers)


class MaxBodySizeMiddleware:
    """Reject oversized HTTP request bodies (Content-Length or streamed) with HTTP 413."""

    def __init__(self, app: ASGIApp, max_body_bytes: int | None = None) -> None:
        self.app = app
        self._max_body_bytes = max_body_bytes

    def _limit(self) -> int:
        if self._max_body_bytes is not None:
            return self._max_body_bytes
        return get_settings().max_request_body_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        limit = self._limit()
        has_content_length = False
        has_transfer_encoding = False
        for raw_name, raw_value in scope.get("headers", []):
            name_lower = raw_name.lower()
            if name_lower == b"content-length":
                has_content_length = True
                try:
                    content_length = int(raw_value.decode("ascii").strip())
                except ValueError:
                    continue
                if content_length > limit:
                    resp = JSONResponse(
                        status_code=413,
                        content={
                            "detail": f"Request body exceeds maximum allowed size of {limit} bytes",
                            "request_id": get_request_id(),
                        },
                    )
                    await resp(scope, receive, send)
                    return
            elif name_lower == b"transfer-encoding":
                has_transfer_encoding = True

        method = str(scope.get("method", "GET")).upper()
        if method not in _BODY_METHODS and not has_content_length and not has_transfer_encoding:
            await self.app(scope, receive, send)
            return

        chunks: list[bytes] = []
        received_bytes = 0
        more_body = True
        while more_body:
            message = await receive()
            msg_type = message["type"]
            if msg_type == "http.disconnect":
                return
            if msg_type == "http.request":
                chunk = message.get("body", b"")
                received_bytes += len(chunk)
                if received_bytes > limit:
                    resp = JSONResponse(
                        status_code=413,
                        content={
                            "detail": f"Request body exceeds maximum allowed size of {limit} bytes",
                            "request_id": get_request_id(),
                        },
                    )
                    await resp(scope, receive, send)
                    return
                if chunk:
                    chunks.append(chunk)
                more_body = bool(message.get("more_body", False))

        full_body = b"".join(chunks)
        body_sent = False

        async def replay_receive() -> Message:
            nonlocal body_sent
            if not body_sent:
                body_sent = True
                return {"type": "http.request", "body": full_body, "more_body": False}
            return await receive()

        await self.app(scope, replay_receive, send)


class _CompaniesContextResolverAdapter:
    def get_company_by_slug(self, slug: str) -> CompanyContext | None:
        return companies_public.get_company_by_slug(slug)

    def list_active_company_slugs(self) -> list[str]:
        return [str(c["slug"]) for c in companies_public.list_active_companies()]


class _AuditOutboxRuntimeAdapter:
    def process_single_event(self, company_ctx: CompanyContext, event_id: UUID) -> bool:
        return audit_public.process_single_outbox_event(company_ctx, event_id)

    def process_pending_events(self, company_ctx: CompanyContext, limit: int) -> int:
        return audit_public.process_pending_outbox(company_ctx, limit=limit)

    def relay_pending_events(
        self,
        company_ctx: CompanyContext,
        *,
        max_batch: int = 10,
        retry_backoff_seconds: int = 30,
        target_event_id: str | None = None,
    ) -> dict[str, int]:
        return audit_public.relay_outbox_events(
            company_ctx,
            max_batch=max_batch,
            retry_backoff_seconds=retry_backoff_seconds,
            target_event_id=target_event_id,
        )


class _IdentityPrincipalLookupAdapter:
    def load_principal_by_user_id(self, user_id: UUID) -> AuthPrincipal | None:
        return identity_public.load_principal_by_user_id(user_id)


def wire_shared_kernel_gateways() -> None:
    """Bind shared_kernel runtime ports to bounded-context public gateways (once at startup)."""
    register_company_context_resolver(_CompaniesContextResolverAdapter())
    register_outbox_runtime_port(_AuditOutboxRuntimeAdapter())
    register_principal_lookup_port(_IdentityPrincipalLookupAdapter())


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    validate_production_security(settings)
    wire_shared_kernel_gateways()
    if settings.bootstrap_on_startup:
        bootstrap_and_seed()
    notification_hub.bind_loop(asyncio.get_running_loop())
    notification_hub.start_pubsub()
    dynamic_outbox_queue.start()
    try:
        yield
    finally:
        dynamic_outbox_queue.stop()
        notification_hub.stop_pubsub()
        notification_hub.bind_loop(None)


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_format)
    validate_production_security(settings)
    wire_shared_kernel_gateways()
    is_prod = settings.environment.strip().lower() == "production"

    app = FastAPI(
        title="Modular Enterprise SaaS Backend",
        version="0.1.0",
        description=(
            "Modular Multi-Tenant Enterprise Platform — Platform Plans & 1% Monthly Billing, "
            "Companies & Branches (Schema + FORCE RLS), Composable Commerce, Double-Entry "
            "Accounting, HRM, Paid Lookup, Blog CMS & Dual-Cloud Floci."
        ),
        docs_url=None if is_prod else "/docs",
        redoc_url=None if is_prod else "/redoc",
        openapi_url=None if is_prod else "/openapi.json",
        lifespan=lifespan,
    )

    register_exception_handlers(app)

    app.add_middleware(MaxBodySizeMiddleware)
    app.add_middleware(UnhandledExceptionMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origin_regex=r"^http://([a-z0-9-]+\.)?localhost(:\d+)?$",
        allow_credentials=True,
        allow_methods=_CORS_ALLOW_METHODS,
        allow_headers=_CORS_ALLOW_HEADERS,
        expose_headers=_CORS_EXPOSE_HEADERS,
    )
    app.add_middleware(SecurityHeadersMiddleware)
    app.add_middleware(RequestIdMiddleware)

    for router in (
        isolation_router,
        audit_router,
        audit_ws_router,
        identity_router,
        kanban_router,
        maintenance_router,
        messaging_router,
        customer_portal_router,
        platform_router,
        platform_ws_router,
        platform_support_router,
        branches_router,
        workspace_router,
        commerce_router,
        inventory_router,
        accounting_router,
        hrm_router,
        lookup_router,
        blog_router,
        async_jobs_router,
    ):
        app.include_router(router)

    return app
