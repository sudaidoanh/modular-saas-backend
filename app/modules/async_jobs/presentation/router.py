from __future__ import annotations

import csv
import io
import json
from typing import Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, File, Response, UploadFile
from sqlalchemy import text

from app.shared_kernel.domain.constants import (
    JobStatus,
    JobType,
    ModuleKey,
    Permission,
    QueueLane,
    StorageBucketKind,
)
from app.shared_kernel.domain.exceptions import DomainError, NotFoundError, ValidationError
from app.shared_kernel.domain.ports import MailPort
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext
from app.shared_kernel.infrastructure.cloud.factory import CloudServices
from app.shared_kernel.infrastructure.db.session import company_session
from app.shared_kernel.infrastructure.mail.smtp_mail import SmtpMailAdapter
from app.shared_kernel.presentation.dependencies import (
    get_cloud_services,
    get_mail_adapter,
    require_company_permission,
    require_module_enabled,
)
from app.shared_kernel.presentation.exception_handlers import raise_http_from_domain

router = APIRouter(prefix="/api/admin/jobs", tags=["async_jobs"])


class AsyncJobsUseCases:
    def __init__(self, cloud: CloudServices, mail: MailPort) -> None:
        self._cloud = cloud
        self._mail = mail

    def enqueue_product_import(
        self, ctx: CompanyContext, csv_bytes: bytes, filename: str, actor_email: str
    ) -> dict[str, Any]:
        job_id = uuid4()
        key = f"{ctx.slug}/imports/{job_id}-{filename}"
        stored = self._cloud.storage.put_object(
            StorageBucketKind.UPLOADS.value, key, csv_bytes, content_type="text/csv"
        )
        msg_id = self._cloud.queue.enqueue(
            QueueLane.FAST.value,
            {
                "job_id": str(job_id),
                "job_type": JobType.IMPORT_PRODUCTS.value,
                "company_slug": ctx.slug,
                "storage_key": stored.key,
                "actor_email": actor_email,
            },
        )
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
                    "prov": self._cloud.provider,
                    "b": stored.bucket,
                    "k": stored.key,
                    "lane": QueueLane.FAST.value,
                    "mid": msg_id,
                    "actor": actor_email,
                },
            )
        return {
            "job_id": str(job_id),
            "status": JobStatus.QUEUED.value,
            "cloud_provider": self._cloud.provider,
            "storage_location": stored.location,
            "message_id": msg_id,
        }

    def enqueue_order_export(self, ctx: CompanyContext, actor_email: str) -> dict[str, Any]:
        job_id = uuid4()
        msg_id = self._cloud.queue.enqueue(
            QueueLane.BATCH.value,
            {
                "job_id": str(job_id),
                "job_type": JobType.EXPORT_ORDERS.value,
                "company_slug": ctx.slug,
                "actor_email": actor_email,
            },
        )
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
                    "prov": self._cloud.provider,
                    "lane": QueueLane.BATCH.value,
                    "mid": msg_id,
                    "actor": actor_email,
                },
            )
        return {
            "job_id": str(job_id),
            "status": JobStatus.QUEUED.value,
            "cloud_provider": self._cloud.provider,
            "message_id": msg_id,
        }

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
                try:
                    if job_type == JobType.IMPORT_PRODUCTS.value:
                        raw = self._cloud.storage.get_object(
                            StorageBucketKind.UPLOADS.value, str(body["storage_key"])
                        )
                        reader = csv.DictReader(io.StringIO(raw.decode("utf-8")))
                        imported = 0
                        with company_session(ctx) as conn:
                            for idx, row in enumerate(reader, start=2):
                                sku = (row.get("sku") or "").strip().upper()
                                name = (row.get("name") or "").strip()
                                price = int(row.get("price_cents") or -1)
                                stock = int(row.get("stock_qty") or 0)
                                if not sku or not name or price < 0:
                                    raise ValidationError(f"Invalid CSV row {idx}")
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
                                        "sku": sku,
                                        "name": name,
                                        "desc": (row.get("description") or "").strip(),
                                        "price": price,
                                        "stock": max(stock, 0),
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
                        self._cloud.queue.ack(lane, msg.receipt_handle)
                        processed.append({"job_id": str(job_id), "summary": summary})

                    elif job_type == JobType.EXPORT_ORDERS.value:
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
                                    r["order_number"],
                                    r["customer_name"],
                                    r["customer_email"],
                                    r["status"],
                                    r["payment_status"],
                                    r["total_cents"],
                                    r["commission_cents"],
                                ]
                            )
                        key = f"{ctx.slug}/exports/orders-{job_id}.csv"
                        stored = self._cloud.storage.put_object(
                            StorageBucketKind.EXPORTS.value, key, buf.getvalue().encode("utf-8")
                        )
                        exp_summary: dict[str, Any] = {
                            "exported_rows": len(rows),
                            "storage_location": stored.location,
                        }
                        with company_session(ctx) as conn:
                            conn.execute(
                                text(
                                    "UPDATE async_jobs SET status = :st, storage_bucket = :b, "
                                    "storage_key = :k, summary_json = CAST(:s AS jsonb), "
                                    "updated_at = NOW() WHERE id = :jid"
                                ),
                                {
                                    "st": JobStatus.COMPLETED.value,
                                    "b": stored.bucket,
                                    "k": stored.key,
                                    "s": json.dumps(exp_summary),
                                    "jid": job_id,
                                },
                            )
                        self._cloud.queue.ack(lane, msg.receipt_handle)
                        processed.append({"job_id": str(job_id), "summary": exp_summary})
                except Exception as exc:
                    dlq_id = self._cloud.queue.send_to_dlq(lane, body, reason=str(exc))
                    self._cloud.queue.ack(lane, msg.receipt_handle)
                    with company_session(ctx) as conn:
                        conn.execute(
                            text(
                                "UPDATE async_jobs SET status = :st, error_message = :err, "
                                "updated_at = NOW() WHERE id = :jid"
                            ),
                            {"st": JobStatus.DEAD_LETTERED.value, "err": str(exc), "jid": job_id},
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
        with company_session(ctx) as conn:
            rows = (
                conn.execute(text("SELECT * FROM async_jobs ORDER BY created_at DESC LIMIT 30"))
                .mappings()
                .all()
            )
        return {
            "cloud_provider": self._cloud.provider,
            "jobs": [
                {
                    **dict(r),
                    "id": str(r["id"]),
                    "company_id": str(r["company_id"]),
                    "created_at": r["created_at"].isoformat(),
                    "updated_at": r["updated_at"].isoformat(),
                }
                for r in rows
            ],
            "dlq": {
                QueueLane.FAST.value: self._cloud.queue.list_dlq(QueueLane.FAST.value),
                QueueLane.BATCH.value: self._cloud.queue.list_dlq(QueueLane.BATCH.value),
            },
        }

    def download_export(self, ctx: CompanyContext, job_id: UUID) -> tuple[str, bytes]:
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
            key = str(row["storage_key"])
        return key.rsplit("/", 1)[-1], self._cloud.storage.get_object(
            StorageBucketKind.EXPORTS.value, key
        )


@router.post("/import-products", status_code=202)
async def import_products(
    file: UploadFile = File(...),
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.ASYNC_JOBS)),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.JOBS_IMPORT)),
    cloud: CloudServices = Depends(get_cloud_services),
    mail: SmtpMailAdapter = Depends(get_mail_adapter),
) -> dict[str, Any]:
    return AsyncJobsUseCases(cloud, mail).enqueue_product_import(
        ctx, await file.read(), file.filename or "products.csv", principal.email
    )


@router.post("/export-orders", status_code=202)
def export_orders(
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.ASYNC_JOBS)),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.JOBS_EXPORT)),
    cloud: CloudServices = Depends(get_cloud_services),
    mail: SmtpMailAdapter = Depends(get_mail_adapter),
) -> dict[str, Any]:
    return AsyncJobsUseCases(cloud, mail).enqueue_order_export(ctx, principal.email)


@router.post("/process")
def process_jobs(
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.ASYNC_JOBS)),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.DASHBOARD_VIEW)),
    cloud: CloudServices = Depends(get_cloud_services),
    mail: SmtpMailAdapter = Depends(get_mail_adapter),
) -> dict[str, Any]:
    return AsyncJobsUseCases(cloud, mail).process_pending(ctx)


@router.get("")
def list_jobs(
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.ASYNC_JOBS)),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.DASHBOARD_VIEW)),
    cloud: CloudServices = Depends(get_cloud_services),
    mail: SmtpMailAdapter = Depends(get_mail_adapter),
) -> dict[str, Any]:
    return AsyncJobsUseCases(cloud, mail).list_jobs(ctx)


@router.get("/{job_id}/download")
def download_export(
    job_id: UUID,
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.ASYNC_JOBS)),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.JOBS_EXPORT)),
    cloud: CloudServices = Depends(get_cloud_services),
    mail: SmtpMailAdapter = Depends(get_mail_adapter),
) -> Response:
    try:
        filename, data = AsyncJobsUseCases(cloud, mail).download_export(ctx, job_id)
        return Response(
            content=data,
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
    except DomainError as exc:
        raise_http_from_domain(exc)
