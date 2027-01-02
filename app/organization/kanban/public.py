from __future__ import annotations

from app.organization.kanban.domain.ports import TenantKanbanRepositoryPort
from app.shared_kernel.domain.ports import TransactionHandle
from app.shared_kernel.domain.value_objects import CompanyContext


def _kanban_repo() -> TenantKanbanRepositoryPort:
    from app.organization.kanban.wiring import get_kanban_repository_port

    return get_kanban_repository_port()


def count_kanban_tasks(
    ctx: CompanyContext,
    *,
    conn: TransactionHandle | None = None,
) -> int:
    return _kanban_repo().count_tasks(ctx, conn=conn)
