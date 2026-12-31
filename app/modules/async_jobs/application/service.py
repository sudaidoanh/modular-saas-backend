from __future__ import annotations

import csv
import io
from typing import Any
from uuid import UUID, uuid4

from app.modules.async_jobs.infrastructure.repository import SqlAlchemyAsyncJobsRepository
from app.shared_kernel.domain.constants import (
    JobStatus,
    JobType,
    QueueLane,
    StorageBucketKind,
)
from app.shared_kernel.domain.exceptions import ValidationError
from app.shared_kernel.domain.ports import MailPort
from app.shared_kernel.domain.value_objects import CompanyContext
from app.shared_kernel.infrastructure.cloud.factory import CloudServices
from app.shared_kernel.infrastructure.observability.request_context import (
    bind_request_context,
    get_request_id,
)
from app.shared_kernel.infrastructure.security.sanitizers import sanitize_csv_cell


class AsyncJobsApplicationService:
    def __init__(
        self,
        cloud: CloudServices,
        mail: MailPort,
        jobs: SqlAlchemyAsyncJobsRepository | None = None,
    ) -> None:
        self._cloud = cloud
        self._mail = mail
        self._jobs = jobs or SqlAlchemyAsyncJobsRepository()

    def enqueue_product_import(
        self, ctx: CompanyContext, raw_csv: bytes, filename: str, actor_email: str
    ) -> dict[str, Any]:
        job_id = uuid4()
        req_id = get_request_id()
        key = f"{ctx.slug}/imports/{job_id}-{filename}"
        stored = self._cloud.storage.put_object(
            StorageBucketKind.UPLOADS.value, key, raw_csv, content_type="text/csv"
        )
        msg_id = self._cloud.queue.enqueue(
            QueueLane.FAST.value,
            {
                "job_id": str(job_id),
                "job_type": JobType.IMPORT_PRODUCTS.value,
                "company_slug": ctx.slug,
                "storage_key": stored.key,
                "actor_email": actor_email,
                "request_id": req_id,
            },
        )
        self._jobs.create_import_job(
            ctx,
            job_id=job_id,
            cloud_provider=self._cloud.provider,
            storage_bucket=stored.bucket,
            storage_key=stored.key,
            message_id=msg_id,
            actor_email=actor_email,
            request_id=req_id,
        )
        return {
            "job_id": str(job_id),
            "status": JobStatus.QUEUED.value,
            "cloud_provider": self._cloud.provider,
            "storage_location": stored.location,
            "message_id": msg_id,
            "request_id": req_id,
        }

    def enqueue_order_export(self, ctx: CompanyContext, actor_email: str) -> dict[str, Any]:
        job_id = uuid4()
        req_id = get_request_id()
        msg_id = self._cloud.queue.enqueue(
            QueueLane.BATCH.value,
            {
                "job_id": str(job_id),
                "job_type": JobType.EXPORT_ORDERS.value,
                "company_slug": ctx.slug,
                "actor_email": actor_email,
                "request_id": req_id,
            },
        )
        self._jobs.create_export_job(
            ctx,
            job_id=job_id,
            cloud_provider=self._cloud.provider,
            message_id=msg_id,
            actor_email=actor_email,
            request_id=req_id,
        )
        return {
            "job_id": str(job_id),
            "status": JobStatus.QUEUED.value,
            "cloud_provider": self._cloud.provider,
            "message_id": msg_id,
            "request_id": req_id,
        }

    @staticmethod
    def _parse_product_csv(raw_csv: bytes) -> list[dict[str, Any]]:
        reader = csv.DictReader(io.StringIO(raw_csv.decode("utf-8")))
        parsed: list[dict[str, Any]] = []
        for idx, row in enumerate(reader, start=2):
            sku = (row.get("sku") or "").strip().upper()
            name = (row.get("name") or "").strip()
            price = int(row.get("price_cents") or -1)
            stock = int(row.get("stock_qty") or 0)
            if not sku or not name or price < 0:
                raise ValidationError(f"Invalid CSV row {idx}")
            parsed.append(
                {
                    "sku": sku,
                    "name": name,
                    "description": (row.get("description") or "").strip(),
                    "price_cents": price,
                    "stock_qty": max(stock, 0),
                }
            )
        return parsed

    @staticmethod
    def _render_orders_csv(rows: list[dict[str, Any]]) -> bytes:
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(
            [
                "order_number",
                "customer_name",
                "customer_email",
                "status",
                "payment_status",
                "total_cents",
                "commission_1pct_cents",
            ]
        )
        for r in rows:
            writer.writerow(
                [
                    sanitize_csv_cell(r["order_number"]),
                    sanitize_csv_cell(r["customer_name"]),
                    sanitize_csv_cell(r["customer_email"]),
                    sanitize_csv_cell(r["status"]),
                    sanitize_csv_cell(r["payment_status"]),
                    sanitize_csv_cell(r["total_cents"]),
                    sanitize_csv_cell(r["commission_cents"]),
                ]
            )
        return buf.getvalue().encode("utf-8")

    def process_pending(self, ctx: CompanyContext) -> dict[str, Any]:
        processed: list[dict[str, Any]] = []
        dead_lettered: list[dict[str, Any]] = []

        for lane in (QueueLane.FAST.value, QueueLane.BATCH.value):
            for msg in self._cloud.queue.receive(lane, max_messages=10):
                body = msg.payload
                if body.get("company_slug") != ctx.slug:
                    continue
                job_id = UUID(str(body["job_id"]))
                job_type = str(body["job_type"])
                raw_job_req = body.get("request_id")
                job_req_id = (
                    str(raw_job_req) if isinstance(raw_job_req, str) and raw_job_req else None
                )
                with bind_request_context(
                    request_id=job_req_id or get_request_id(),
                    company_slug=ctx.slug,
                    actor_email=str(body.get("actor_email", "")) or None,
                ):
                    try:
                        if job_type == JobType.IMPORT_PRODUCTS.value:
                            raw = self._cloud.storage.get_object(
                                StorageBucketKind.UPLOADS.value, str(body["storage_key"])
                            )
                            parsed_rows = self._parse_product_csv(raw)
                            summary = self._jobs.import_products_and_complete_job(
                                ctx,
                                job_id=job_id,
                                rows=parsed_rows,
                                actor_email=str(body.get("actor_email", "")),
                            )
                            self._cloud.queue.ack(lane, msg.receipt_handle)
                            processed.append({"job_id": str(job_id), "summary": summary})

                        elif job_type == JobType.EXPORT_ORDERS.value:
                            rows = self._jobs.list_orders_for_export(ctx)
                            csv_payload = self._render_orders_csv(rows)
                            key = f"{ctx.slug}/exports/orders-{job_id}.csv"
                            stored = self._cloud.storage.put_object(
                                StorageBucketKind.EXPORTS.value, key, csv_payload
                            )
                            exp_summary: dict[str, Any] = {
                                "exported_rows": len(rows),
                                "storage_location": stored.location,
                            }
                            self._jobs.mark_export_job_completed(
                                ctx,
                                job_id=job_id,
                                storage_bucket=stored.bucket,
                                storage_key=stored.key,
                                summary=exp_summary,
                            )
                            self._cloud.queue.ack(lane, msg.receipt_handle)
                            processed.append({"job_id": str(job_id), "summary": exp_summary})
                    except Exception as exc:
                        dlq_id = self._cloud.queue.send_to_dlq(lane, body, reason=str(exc))
                        self._cloud.queue.ack(lane, msg.receipt_handle)
                        self._jobs.mark_job_dead_lettered(
                            ctx, job_id=job_id, error_message=str(exc)
                        )
                        dead_lettered.append(
                            {"job_id": str(job_id), "dlq_message_id": dlq_id, "reason": str(exc)}
                        )

        return {
            "cloud_provider": self._cloud.provider,
            "processed": processed,
            "dead_lettered": dead_lettered,
        }

    def list_jobs(self, ctx: CompanyContext) -> dict[str, Any]:
        jobs = self._jobs.list_recent_jobs(ctx, limit=30)
        return {
            "cloud_provider": self._cloud.provider,
            "jobs": jobs,
            "dlq": {
                QueueLane.FAST.value: self._cloud.queue.list_dlq(QueueLane.FAST.value),
                QueueLane.BATCH.value: self._cloud.queue.list_dlq(QueueLane.BATCH.value),
            },
        }

    def list_jobs_paginated(
        self,
        ctx: CompanyContext,
        *,
        status: str | None = None,
        job_type: str | None = None,
        request_id: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[dict[str, Any], int]:
        jobs, total_count = self._jobs.list_jobs_paginated(
            ctx,
            status=status,
            job_type=job_type,
            request_id=request_id,
            page=page,
            page_size=page_size,
        )
        return (
            {
                "cloud_provider": self._cloud.provider,
                "jobs": jobs,
                "dlq": {
                    QueueLane.FAST.value: self._cloud.queue.list_dlq(QueueLane.FAST.value),
                    QueueLane.BATCH.value: self._cloud.queue.list_dlq(QueueLane.BATCH.value),
                },
            },
            total_count,
        )

    def download_export(self, ctx: CompanyContext, job_id: UUID) -> tuple[str, bytes]:
        key = self._jobs.get_completed_export_storage_key(ctx, job_id)
        return key.rsplit("/", 1)[-1], self._cloud.storage.get_object(
            StorageBucketKind.EXPORTS.value, key
        )
