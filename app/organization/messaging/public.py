from __future__ import annotations

from sqlalchemy import Connection

from app.organization.messaging.infrastructure.repository import (
    SqlAlchemyTenantMessagingRepository,
)
from app.shared_kernel.domain.value_objects import CompanyContext


def count_tenant_messages(
    ctx: CompanyContext,
    *,
    conn: Connection | None = None,
) -> int:
    return SqlAlchemyTenantMessagingRepository().count_messages(ctx, conn=conn)
