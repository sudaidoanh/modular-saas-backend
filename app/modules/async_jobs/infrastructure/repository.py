from __future__ import annotations

from contextlib import nullcontext
from typing import Any
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.sql.elements import ColumnElement

from app.modules.async_jobs.infrastructure.models import AsyncJobModel
from app.modules.commerce import public as commerce_public
from app.shared_kernel.domain.constants import JobStatus, JobType, QueueLane
from app.shared_kernel.domain.exceptions import NotFoundError
from app.shared_kernel.domain.ports import TransactionHandle
from app.shared_kernel.domain.value_objects import CompanyContext
from app.shared_kernel.infrastructure.db.orm import orm_session
from app.shared_kernel.infrastructure.db.pg_introspection import table_exists
from app.shared_kernel.infrastructure.db.session import (
    company_read_only_session,
    company_session,
    narrow_connection,
)
from app.shared_kernel.infrastructure.observability.request_context import get_request_id


class SqlAlchemyAsyncJobsRepository:
    @staticmethod
    def _serialize_job(model: AsyncJobModel) -> dict[str, Any]:
        return {
            "id": str(model.id),
            "company_id": str(model.company_id),
            "job_type": str(model.job_type),
            "status": str(model.status),
            "cloud_provider": str(model.cloud_provider),
            "storage_bucket": str(model.storage_bucket),
            "storage_key": str(model.storage_key),
            "queue_lane": str(model.queue_lane),
            "message_id": str(model.message_id),
            "summary_json": dict(model.summary_json) if model.summary_json else {},
            "error_message": str(model.error_message),
            "created_by": str(model.created_by),
            "request_id": model.request_id,
            "created_at": model.created_at.isoformat(),
            "updated_at": model.updated_at.isoformat(),
        }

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
    ) -> None:
        effective_req_id = request_id if request_id is not None else get_request_id()
        with company_session(ctx) as conn:
            db = orm_session(conn)
            db.add(
                AsyncJobModel(
                    id=job_id,
                    company_id=ctx.company_id,
                    job_type=JobType.IMPORT_PRODUCTS.value,
                    status=JobStatus.QUEUED.value,
                    cloud_provider=cloud_provider,
                    storage_bucket=storage_bucket,
                    storage_key=storage_key,
                    queue_lane=QueueLane.FAST.value,
                    message_id=message_id,
                    created_by=actor_email,
                    request_id=effective_req_id,
                )
            )
            db.flush()

    def create_export_job(
        self,
        ctx: CompanyContext,
        *,
        job_id: UUID,
        cloud_provider: str,
        message_id: str,
        actor_email: str,
        request_id: str | None = None,
    ) -> None:
        effective_req_id = request_id if request_id is not None else get_request_id()
        with company_session(ctx) as conn:
            db = orm_session(conn)
            db.add(
                AsyncJobModel(
                    id=job_id,
                    company_id=ctx.company_id,
                    job_type=JobType.EXPORT_ORDERS.value,
                    status=JobStatus.QUEUED.value,
                    cloud_provider=cloud_provider,
                    queue_lane=QueueLane.BATCH.value,
                    message_id=message_id,
                    created_by=actor_email,
                    request_id=effective_req_id,
                )
            )
            db.flush()

    def import_products_and_complete_job(
        self,
        ctx: CompanyContext,
        *,
        job_id: UUID,
        rows: list[dict[str, Any]],
        actor_email: str = "",
    ) -> dict[str, Any]:
        with company_session(ctx) as conn:
            summary: dict[str, Any] = commerce_public.bulk_upsert_products_from_csv(
                ctx,
                rows=rows,
                actor_email=actor_email,
                conn=conn,
            )
            orm_session(conn).execute(
                update(AsyncJobModel)
                .where(AsyncJobModel.id == job_id)
                .values(
                    status=JobStatus.COMPLETED.value,
                    summary_json=summary,
                    updated_at=func.now(),
                )
            )
        return summary

    def list_orders_for_export(self, ctx: CompanyContext) -> list[dict[str, Any]]:
        with company_read_only_session(ctx) as conn:
            return commerce_public.export_orders_rows(ctx, conn=conn)

    def mark_export_job_completed(
        self,
        ctx: CompanyContext,
        *,
        job_id: UUID,
        storage_bucket: str,
        storage_key: str,
        summary: dict[str, Any],
    ) -> None:
        with company_session(ctx) as conn:
            orm_session(conn).execute(
                update(AsyncJobModel)
                .where(AsyncJobModel.id == job_id)
                .values(
                    status=JobStatus.COMPLETED.value,
                    storage_bucket=storage_bucket,
                    storage_key=storage_key,
                    summary_json=summary,
                    updated_at=func.now(),
                )
            )

    def mark_job_dead_lettered(
        self,
        ctx: CompanyContext,
        *,
        job_id: UUID,
        error_message: str,
    ) -> None:
        with company_session(ctx) as conn:
            orm_session(conn).execute(
                update(AsyncJobModel)
                .where(AsyncJobModel.id == job_id)
                .values(
                    status=JobStatus.DEAD_LETTERED.value,
                    error_message=error_message,
                    updated_at=func.now(),
                )
            )

    def list_recent_jobs(self, ctx: CompanyContext, *, limit: int = 30) -> list[dict[str, Any]]:
        with company_read_only_session(ctx) as conn:
            models = (
                orm_session(conn)
                .scalars(
                    select(AsyncJobModel).order_by(AsyncJobModel.created_at.desc()).limit(limit)
                )
                .all()
            )
            return [self._serialize_job(m) for m in models]

    def list_jobs_paginated(
        self,
        ctx: CompanyContext,
        *,
        status: str | None = None,
        job_type: str | None = None,
        request_id: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        conditions: list[ColumnElement[bool]] = []
        clean_status = status.strip() if status else ""
        if clean_status:
            conditions.append(AsyncJobModel.status == clean_status)
        clean_type = job_type.strip() if job_type else ""
        if clean_type:
            conditions.append(AsyncJobModel.job_type == clean_type)
        clean_req = request_id.strip() if request_id else ""
        if clean_req:
            conditions.append(AsyncJobModel.request_id.startswith(clean_req, autoescape=True))

        offset = (page - 1) * page_size
        with company_read_only_session(ctx) as conn:
            db = orm_session(conn)
            total_count = int(
                db.scalar(select(func.count()).select_from(AsyncJobModel).where(*conditions)) or 0
            )
            models = db.scalars(
                select(AsyncJobModel)
                .where(*conditions)
                .order_by(AsyncJobModel.created_at.desc(), AsyncJobModel.id.asc())
                .limit(page_size)
                .offset(offset)
            ).all()
            return [self._serialize_job(m) for m in models], total_count

    def get_completed_export_storage_key(self, ctx: CompanyContext, job_id: UUID) -> str:
        with company_read_only_session(ctx) as conn:
            model = orm_session(conn).scalar(
                select(AsyncJobModel).where(AsyncJobModel.id == job_id)
            )
            if model is None or model.status != JobStatus.COMPLETED.value or not model.storage_key:
                raise NotFoundError("Completed export artifact not found")
            return str(model.storage_key)

    def list_jobs_by_request_id(
        self,
        ctx: CompanyContext,
        request_id: str,
        *,
        limit: int = 200,
        conn: TransactionHandle | None = None,
    ) -> list[dict[str, Any]]:
        clean_req = request_id.strip()
        if not clean_req:
            return []
        safe_limit = max(1, min(int(limit), 500))
        narrowed = narrow_connection(conn)
        cm = nullcontext(narrowed) if narrowed is not None else company_read_only_session(ctx)
        with cm as active_conn:
            if not table_exists(active_conn, ctx.schema_name, "async_jobs"):
                return []
            models = (
                orm_session(active_conn)
                .scalars(
                    select(AsyncJobModel)
                    .where(AsyncJobModel.request_id == clean_req)
                    .order_by(AsyncJobModel.created_at.asc(), AsyncJobModel.id.asc())
                    .limit(safe_limit)
                )
                .all()
            )
            return [self._serialize_job(m) for m in models]

    def count_jobs(
        self,
        ctx: CompanyContext,
        *,
        conn: TransactionHandle | None = None,
    ) -> int:
        narrowed = narrow_connection(conn)
        cm = nullcontext(narrowed) if narrowed is not None else company_read_only_session(ctx)
        with cm as active_conn:
            if not table_exists(active_conn, ctx.schema_name, "async_jobs"):
                return 0
            return int(
                orm_session(active_conn).scalar(select(func.count()).select_from(AsyncJobModel))
                or 0
            )
