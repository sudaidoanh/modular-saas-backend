from __future__ import annotations

import json
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import text

from app.shared_kernel.domain.constants import JobStatus, JobType, QueueLane
from app.shared_kernel.domain.exceptions import NotFoundError
from app.shared_kernel.domain.value_objects import CompanyContext
from app.shared_kernel.infrastructure.db.session import company_session


class SqlAlchemyAsyncJobsRepository:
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
    ) -> None:
        with company_session(ctx) as conn:
            conn.execute(
                text(
                    "INSERT INTO async_jobs (id, company_id, job_type, status, cloud_provider, "
                    "storage_bucket, storage_key, queue_lane, message_id, created_by) "
                    "VALUES (:id, :cid, :jt, :st, :prov, :b, :k, :lane, :mid, :actor)"
                ),
                {
                    "id": job_id,
                    "cid": ctx.company_id,
                    "jt": JobType.IMPORT_PRODUCTS.value,
                    "st": JobStatus.QUEUED.value,
                    "prov": cloud_provider,
                    "b": storage_bucket,
                    "k": storage_key,
                    "lane": QueueLane.FAST.value,
                    "mid": message_id,
                    "actor": actor_email,
                },
            )

    def create_export_job(
        self,
        ctx: CompanyContext,
        *,
        job_id: UUID,
        cloud_provider: str,
        message_id: str,
        actor_email: str,
    ) -> None:
        with company_session(ctx) as conn:
            conn.execute(
                text(
                    "INSERT INTO async_jobs (id, company_id, job_type, status, cloud_provider, "
                    "queue_lane, message_id, created_by) "
                    "VALUES (:id, :cid, :jt, :st, :prov, :lane, :mid, :actor)"
                ),
                {
                    "id": job_id,
                    "cid": ctx.company_id,
                    "jt": JobType.EXPORT_ORDERS.value,
                    "st": JobStatus.QUEUED.value,
                    "prov": cloud_provider,
                    "lane": QueueLane.BATCH.value,
                    "mid": message_id,
                    "actor": actor_email,
                },
            )

    def import_products_and_complete_job(
        self,
        ctx: CompanyContext,
        *,
        job_id: UUID,
        rows: list[dict[str, Any]],
    ) -> dict[str, Any]:
        imported = 0
        with company_session(ctx) as conn:
            for item in rows:
                conn.execute(
                    text(
                        "INSERT INTO products (id, company_id, sku, name, "
                        "description, price_cents, stock_qty) "
                        "VALUES (:id, :cid, :sku, :name, :desc, :price, :stock) "
                        "ON CONFLICT (sku) DO UPDATE SET name = EXCLUDED.name, "
                        "price_cents = EXCLUDED.price_cents, "
                        "stock_qty = EXCLUDED.stock_qty"
                    ),
                    {
                        "id": uuid4(),
                        "cid": ctx.company_id,
                        "sku": item["sku"],
                        "name": item["name"],
                        "desc": item["description"],
                        "price": item["price_cents"],
                        "stock": item["stock_qty"],
                    },
                )
                imported += 1
            summary: dict[str, Any] = {"imported_rows": imported}
            conn.execute(
                text(
                    "UPDATE async_jobs SET status = :st, "
                    "summary_json = CAST(:s AS jsonb), updated_at = NOW() "
                    "WHERE id = :jid"
                ),
                {
                    "st": JobStatus.COMPLETED.value,
                    "s": json.dumps(summary),
                    "jid": job_id,
                },
            )
        return summary

    def list_orders_for_export(self, ctx: CompanyContext) -> list[dict[str, Any]]:
        with company_session(ctx) as conn:
            rows = (
                conn.execute(
                    text(
                        "SELECT order_number, customer_name, customer_email, "
                        "status, payment_status, total_cents, commission_cents "
                        "FROM orders ORDER BY created_at DESC"
                    )
                )
                .mappings()
                .all()
            )
            return [dict(r) for r in rows]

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
            conn.execute(
                text(
                    "UPDATE async_jobs SET status = :st, storage_bucket = :b, "
                    "storage_key = :k, summary_json = CAST(:s AS jsonb), "
                    "updated_at = NOW() WHERE id = :jid"
                ),
                {
                    "st": JobStatus.COMPLETED.value,
                    "b": storage_bucket,
                    "k": storage_key,
                    "s": json.dumps(summary),
                    "jid": job_id,
                },
            )

    def mark_job_dead_lettered(
        self,
        ctx: CompanyContext,
        *,
        job_id: UUID,
        error_message: str,
    ) -> None:
        with company_session(ctx) as conn:
            conn.execute(
                text(
                    "UPDATE async_jobs SET status = :st, error_message = :err, "
                    "updated_at = NOW() WHERE id = :jid"
                ),
                {"st": JobStatus.DEAD_LETTERED.value, "err": error_message, "jid": job_id},
            )

    def list_recent_jobs(self, ctx: CompanyContext, *, limit: int = 30) -> list[dict[str, Any]]:
        with company_session(ctx) as conn:
            rows = (
                conn.execute(
                    text("SELECT * FROM async_jobs ORDER BY created_at DESC LIMIT :lim"),
                    {"lim": limit},
                )
                .mappings()
                .all()
            )
        return [
            {
                **dict(r),
                "id": str(r["id"]),
                "company_id": str(r["company_id"]),
                "created_at": r["created_at"].isoformat(),
                "updated_at": r["updated_at"].isoformat(),
            }
            for r in rows
        ]

    def list_jobs_paginated(
        self,
        ctx: CompanyContext,
        *,
        status: str | None = None,
        job_type: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        where_clauses = ["1=1"]
        params: dict[str, Any] = {}
        clean_status = status.strip() if status else ""
        if clean_status:
            where_clauses.append("status = :st_val")
            params["st_val"] = clean_status
        clean_type = job_type.strip() if job_type else ""
        if clean_type:
            where_clauses.append("job_type = :jt_val")
            params["jt_val"] = clean_type

        where_sql = "WHERE " + " AND ".join(where_clauses)
        offset = (page - 1) * page_size
        with company_session(ctx) as conn:
            total_count = int(
                conn.execute(
                    text(f"SELECT COUNT(*) FROM async_jobs {where_sql}"), params
                ).scalar_one()
            )
            rows = (
                conn.execute(
                    text(
                        f"SELECT * FROM async_jobs {where_sql} "
                        "ORDER BY created_at DESC, id ASC LIMIT :limit_val OFFSET :offset_val"
                    ),
                    {**params, "limit_val": page_size, "offset_val": offset},
                )
                .mappings()
                .all()
            )
        items = [
            {
                **dict(r),
                "id": str(r["id"]),
                "company_id": str(r["company_id"]),
                "created_at": r["created_at"].isoformat(),
                "updated_at": r["updated_at"].isoformat(),
            }
            for r in rows
        ]
        return items, total_count

    def get_completed_export_storage_key(self, ctx: CompanyContext, job_id: UUID) -> str:
        with company_session(ctx) as conn:
            row = (
                conn.execute(
                    text("SELECT storage_key, status FROM async_jobs WHERE id = :jid"),
                    {"jid": job_id},
                )
                .mappings()
                .first()
            )
            if not row or row["status"] != JobStatus.COMPLETED.value or not row["storage_key"]:
                raise NotFoundError("Completed export artifact not found")
            return str(row["storage_key"])
