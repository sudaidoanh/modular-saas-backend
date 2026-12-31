from __future__ import annotations

from sqlalchemy import Connection

from app.modules.async_jobs.infrastructure.repository import SqlAlchemyAsyncJobsRepository
from app.shared_kernel.domain.value_objects import CompanyContext


def count_async_jobs(
    ctx: CompanyContext,
    *,
    conn: Connection | None = None,
) -> int:
    return SqlAlchemyAsyncJobsRepository().count_jobs(ctx, conn=conn)
