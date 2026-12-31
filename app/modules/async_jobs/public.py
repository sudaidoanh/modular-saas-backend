from __future__ import annotations

from typing import Any

from sqlalchemy import Connection

from app.modules.async_jobs.infrastructure.repository import SqlAlchemyAsyncJobsRepository
from app.shared_kernel.domain.value_objects import CompanyContext


def count_async_jobs(
    ctx: CompanyContext,
    *,
    conn: Connection | None = None,
) -> int:
    return SqlAlchemyAsyncJobsRepository().count_jobs(ctx, conn=conn)


def list_jobs_by_request_id(
    ctx: CompanyContext,
    request_id: str,
    *,
    conn: Connection | None = None,
) -> list[dict[str, Any]]:
    return SqlAlchemyAsyncJobsRepository().list_jobs_by_request_id(ctx, request_id, conn=conn)
