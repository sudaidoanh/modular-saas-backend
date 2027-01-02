from __future__ import annotations

from uuid import UUID

from app.organization.maintenance.domain.ports import MaintenanceRepositoryPort
from app.shared_kernel.domain.ports import TransactionHandle
from app.shared_kernel.domain.value_objects import CompanyContext


def _maintenance_repo() -> MaintenanceRepositoryPort:
    from app.organization.maintenance.wiring import get_maintenance_repository_port

    return get_maintenance_repository_port()


def has_active_module_grant(
    ctx: CompanyContext,
    technician_user_id: UUID,
    module_code: str,
    *,
    conn: TransactionHandle | None = None,
) -> bool:
    grant = _maintenance_repo().has_active_grant(
        ctx,
        technician_user_id,
        module_code,
        conn=conn,
    )
    return grant is not None


def count_pending_requests(
    ctx: CompanyContext,
    *,
    conn: TransactionHandle | None = None,
) -> int:
    return _maintenance_repo().count_pending_requests(ctx, conn=conn)
