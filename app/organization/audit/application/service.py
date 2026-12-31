from __future__ import annotations

from typing import Any

from app.modules.async_jobs import public as async_jobs_public
from app.organization.audit.infrastructure.repository import (
    SqlAlchemyAuditRepository,
    SqlAlchemyOutboxRepository,
)
from app.platform.companies.public import get_company_by_slug
from app.platform.payments import public as payments_public
from app.shared_kernel.domain.constants import AuthRealm
from app.shared_kernel.domain.exceptions import (
    AuthenticationError,
    AuthorizationError,
    ValidationError,
)
from app.shared_kernel.domain.ports import MailPort
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext
from app.shared_kernel.infrastructure.observability.request_context import SAFE_REQUEST_ID_RE
from app.shared_kernel.infrastructure.realtime.dynamic_outbox_queue import dynamic_outbox_queue
from app.shared_kernel.infrastructure.realtime.ws_hub import notification_hub
from app.shared_kernel.infrastructure.security.jwt_service import decode_access_token
from app.shared_kernel.infrastructure.security.principal_repository import (
    SqlAlchemyPrincipalRepository,
)


class AuditApplicationService:
    def __init__(
        self,
        audit_repo: SqlAlchemyAuditRepository | None = None,
        outbox_repo: SqlAlchemyOutboxRepository | None = None,
    ) -> None:
        self._audit = audit_repo or SqlAlchemyAuditRepository()
        self._outbox = outbox_repo or SqlAlchemyOutboxRepository()

    def authenticate_tenant_ws(self, token: str | None, company_slug: str) -> AuthPrincipal:
        if not token or not token.strip():
            raise AuthenticationError("Missing authentication token")
        decoded = decode_access_token(token.strip())
        principal = SqlAlchemyPrincipalRepository().load_principal(decoded.user_id)
        if principal is None:
            raise AuthenticationError("User account no longer exists")
        if decoded.realm != principal.realm:
            raise AuthenticationError("Token realm no longer matches account")
        norm_slug = company_slug.strip().lower()
        if (
            principal.is_platform_admin
            or principal.realm != AuthRealm.TENANT
            or principal.role_for_company(norm_slug) is None
        ):
            raise AuthorizationError("Forbidden: tenant isolation enforced")
        if get_company_by_slug(norm_slug) is None:
            raise AuthorizationError("Forbidden: company workspace is not active")
        return principal

    def list_logs_paginated(
        self,
        ctx: CompanyContext,
        *,
        branch_id: str | None = None,
        q: str | None = None,
        action: str | None = None,
        request_id: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        return self._audit.list_logs_paginated(
            ctx,
            branch_id=branch_id,
            q=q,
            action=action,
            request_id=request_id,
            page=page,
            page_size=page_size,
        )

    def list_outbox_events_paginated(
        self,
        ctx: CompanyContext,
        *,
        status: str | None = None,
        request_id: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        return self._outbox.list_events_paginated(
            ctx,
            status=status,
            request_id=request_id,
            page=page,
            page_size=page_size,
        )

    def get_request_trace(
        self,
        ctx: CompanyContext,
        request_id: str,
    ) -> dict[str, Any]:
        clean_req = request_id.strip()
        if not SAFE_REQUEST_ID_RE.match(clean_req):
            raise ValidationError(
                f"Invalid request_id '{request_id}': must match 1-64 safe characters [A-Za-z0-9._-]"
            )
        audit_logs = self._audit.list_logs_by_request_id(ctx, clean_req)
        outbox_events = self._outbox.list_outbox_by_request_id(ctx, clean_req)
        async_jobs = async_jobs_public.list_jobs_by_request_id(ctx, clean_req)
        payment_ledger = payments_public.list_ledger_by_request_id(ctx, clean_req)
        return {
            "request_id": clean_req,
            "company_slug": ctx.slug,
            "counts": {
                "audit_logs": len(audit_logs),
                "outbox_events": len(outbox_events),
                "async_jobs": len(async_jobs),
                "payment_ledger": len(payment_ledger),
            },
            "audit_logs": audit_logs,
            "outbox_events": outbox_events,
            "async_jobs": async_jobs,
            "payment_ledger": payment_ledger,
        }

    def relay_outbox_events(self, ctx: CompanyContext, mail: MailPort) -> dict[str, int]:
        return self._outbox.relay_pending_events(ctx, mail)

    def get_outbox_queue_status(self) -> dict[str, Any]:
        return dynamic_outbox_queue.get_metrics()

    def dispatch_pending_outbox_events(self, ctx: CompanyContext) -> dict[str, Any]:
        pending_events, _ = self._outbox.list_events_paginated(
            ctx,
            status="pending",
            page=1,
            page_size=200,
        )
        for ev in pending_events:
            dynamic_outbox_queue.enqueue(ctx.slug, str(ev["id"]), request_id=ev.get("request_id"))
        return {
            "dispatched_count": len(pending_events),
            "queue_metrics": dynamic_outbox_queue.get_metrics(),
        }

    def list_tenant_notifications(
        self,
        company_slug: str,
        *,
        limit: int = 30,
        user_id: str | None = None,
        role: str | None = None,
    ) -> dict[str, Any]:
        channel = f"tenant:{company_slug.strip().lower()}"
        return {
            "unread_count": notification_hub.unread_count(channel, user_id=user_id, role=role),
            "notifications": notification_hub.list_notifications(
                channel, limit=limit, user_id=user_id, role=role
            ),
        }

    def mark_tenant_notifications_read(self, company_slug: str) -> dict[str, int]:
        channel = f"tenant:{company_slug.strip().lower()}"
        return {"marked_read": notification_hub.mark_all_read(channel)}
