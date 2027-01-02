from __future__ import annotations

from typing import Any, Protocol
from uuid import UUID

from app.shared_kernel.domain.ports import TransactionHandle
from app.shared_kernel.domain.value_objects import CompanyContext


class AsyncJobsRepositoryPort(Protocol):
    def create_import_job(
        self,
        ctx: CompanyContext,
        *,
        job_id: UUID,
        cloud_provider: str,
        storage_bucket: str,
        storage_key: str,
        message_id: str,
        actor_email: str,
        request_id: str | None = None,
    ) -> None: ...

    def create_export_job(
        self,
        ctx: CompanyContext,
        *,
        job_id: UUID,
        cloud_provider: str,
        message_id: str,
        actor_email: str,
        request_id: str | None = None,
    ) -> None: ...

    def import_products_and_complete_job(
        self,
        ctx: CompanyContext,
        *,
        job_id: UUID,
        rows: list[dict[str, Any]],
        actor_email: str = "",
    ) -> dict[str, Any]: ...

    def list_orders_for_export(self, ctx: CompanyContext) -> list[dict[str, Any]]: ...

    def mark_export_job_completed(
        self,
        ctx: CompanyContext,
        *,
        job_id: UUID,
        storage_bucket: str,
        storage_key: str,
        summary: dict[str, Any],
    ) -> None: ...

    def mark_job_dead_lettered(
        self,
        ctx: CompanyContext,
        *,
        job_id: UUID,
        error_message: str,
    ) -> None: ...

    def list_recent_jobs(self, ctx: CompanyContext, *, limit: int = 30) -> list[dict[str, Any]]: ...

    def list_jobs_paginated(
        self,
        ctx: CompanyContext,
        *,
        status: str | None = None,
        job_type: str | None = None,
        request_id: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]: ...

    def get_completed_export_storage_key(self, ctx: CompanyContext, job_id: UUID) -> str: ...

    def list_jobs_by_request_id(
        self,
        ctx: CompanyContext,
        request_id: str,
        *,
        limit: int = 200,
        conn: TransactionHandle | None = None,
    ) -> list[dict[str, Any]]: ...

    def count_jobs(
        self,
        ctx: CompanyContext,
        *,
        conn: TransactionHandle | None = None,
    ) -> int: ...
