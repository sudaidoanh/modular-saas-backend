from __future__ import annotations

from sqlalchemy import Connection

from app.organization.kanban.infrastructure.repository import SqlAlchemyTenantKanbanRepository
from app.shared_kernel.domain.value_objects import CompanyContext


def count_kanban_tasks(
    ctx: CompanyContext,
    *,
    conn: Connection | None = None,
) -> int:
    return SqlAlchemyTenantKanbanRepository().count_tasks(ctx, conn=conn)
