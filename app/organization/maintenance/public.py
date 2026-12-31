from __future__ import annotations

from uuid import UUID

from sqlalchemy import Connection

from app.organization.maintenance.infrastructure.repository import (
    SqlAlchemyMaintenanceRepository,
)
from app.shared_kernel.domain.value_objects import CompanyContext


def has_active_module_grant(
    ctx: CompanyContext,
    technician_user_id: UUID,
    module_code: str,
    *,
    conn: Connection | None = None,
) -> bool:
    grant = SqlAlchemyMaintenanceRepository().has_active_grant(
        ctx,
        technician_user_id,
        module_code,
        conn=conn,
    )
    return grant is not None


def count_pending_requests(
    ctx: CompanyContext,
    *,
    conn: Connection | None = None,
) -> int:
    return SqlAlchemyMaintenanceRepository().count_pending_requests(ctx, conn=conn)
