from __future__ import annotations

from typing import Any

from app.organization.audit.infrastructure.repository import (
    SqlAlchemyAuditRepository,
    SqlAlchemyOutboxRepository,
)
from app.platform.companies.infrastructure.repository import SqlAlchemyCompanyRepository
from app.shared_kernel.domain.constants import AuthRealm
from app.shared_kernel.domain.exceptions import (
    AuthenticationError,
    AuthorizationError,
    NotFoundError,
)
from app.shared_kernel.domain.ports import MailPort
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext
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
        try:
            SqlAlchemyCompanyRepository().get_active_company_by_slug(norm_slug)
        except NotFoundError as exc:
            raise AuthorizationError("Forbidden: company workspace is not active") from exc
        return principal

    def list_logs_paginated(
        self,
        ctx: CompanyContext,
        *,
        branch_id: str | None = None,
        q: str | None = None,
        action: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        return self._audit.list_logs_paginated(
            ctx,
            branch_id=branch_id,
            q=q,
            action=action,
            page=page,
            page_size=page_size,
        )

    def list_outbox_events_paginated(
        self,
        ctx: CompanyContext,
        *,
        status: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        return self._outbox.list_events_paginated(
            ctx,
            status=status,
            page=page,
            page_size=page_size,
        )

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
            dynamic_outbox_queue.enqueue(ctx.slug, str(ev["id"]))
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
