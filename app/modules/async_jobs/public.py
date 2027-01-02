from __future__ import annotations

from typing import Any

from app.modules.async_jobs.domain.ports import AsyncJobsRepositoryPort
from app.shared_kernel.domain.ports import TransactionHandle
from app.shared_kernel.domain.value_objects import CompanyContext


def _async_jobs_repo() -> AsyncJobsRepositoryPort:
    from app.modules.async_jobs.wiring import get_async_jobs_repository_port

    return get_async_jobs_repository_port()


def count_async_jobs(
    ctx: CompanyContext,
    *,
    conn: TransactionHandle | None = None,
) -> int:
    return _async_jobs_repo().count_jobs(ctx, conn=conn)


def list_jobs_by_request_id(
    ctx: CompanyContext,
    request_id: str,
    *,
    conn: TransactionHandle | None = None,
) -> list[dict[str, Any]]:
    return _async_jobs_repo().list_jobs_by_request_id(ctx, request_id, conn=conn)
