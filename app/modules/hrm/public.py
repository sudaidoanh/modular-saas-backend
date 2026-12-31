from __future__ import annotations

from sqlalchemy import Connection

from app.modules.hrm.infrastructure.repository import SqlAlchemyHrmRepository
from app.shared_kernel.domain.value_objects import CompanyContext


def count_employees(
    ctx: CompanyContext,
    *,
    conn: Connection | None = None,
) -> int:
    return SqlAlchemyHrmRepository().count_employees(ctx, conn=conn)
