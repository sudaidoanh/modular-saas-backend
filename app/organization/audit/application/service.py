from __future__ import annotations

from typing import Any

from app.organization.audit.infrastructure.repository import (
    SqlAlchemyAuditRepository,
    SqlAlchemyOutboxRepository,
)
from app.shared_kernel.domain.ports import MailPort
from app.shared_kernel.domain.value_objects import CompanyContext


class AuditApplicationService:
    def __init__(
        self,
        audit_repo: SqlAlchemyAuditRepository | None = None,
        outbox_repo: SqlAlchemyOutboxRepository | None = None,
    ) -> None:
        self._audit = audit_repo or SqlAlchemyAuditRepository()
        self._outbox = outbox_repo or SqlAlchemyOutboxRepository()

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
