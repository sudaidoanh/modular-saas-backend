from __future__ import annotations

import json
from typing import Any
from uuid import uuid4

from sqlalchemy import bindparam, text

from app.shared_kernel.domain.constants import ModuleKey
from app.shared_kernel.domain.value_objects import CompanyContext
from app.shared_kernel.infrastructure.db.session import company_session, control_session


class SqlAlchemyCustomerPortalRepository:
    def store_otp_challenge(
        self,
        ctx: CompanyContext,
        norm_email: str,
        code_hash: str,
    ) -> None:
        with control_session() as conn:
            conn.execute(
                text(
                    "UPDATE public.customer_otp_codes "
                    "SET consumed_at = NOW() "
                    "WHERE company_id = :cid "
                    "  AND lower(email) = lower(:email) "
                    "  AND consumed_at IS NULL"
                ),
                {
                    "cid": ctx.company_id,
                    "email": norm_email,
                },
            )
            conn.execute(
                text(
                    "INSERT INTO public.customer_otp_codes "
                    "(id, company_id, email, code_hash, expires_at) "
                    "VALUES (:id, :cid, :email, :chash, NOW() + INTERVAL '10 minutes')"
                ),
                {
                    "id": uuid4(),
                    "cid": ctx.company_id,
                    "email": norm_email,
                    "chash": code_hash,
                },
            )

    def consume_otp_challenge(
        self,
        ctx: CompanyContext,
        norm_email: str,
        code_hash: str,
        *,
        max_failed_attempts: int = 5,
    ) -> bool:
        with control_session() as conn:
            consumed = conn.execute(
                text(
                    "UPDATE public.customer_otp_codes "
                    "SET consumed_at = NOW() "
                    "WHERE id = ("
                    "    SELECT id FROM public.customer_otp_codes "
                    "    WHERE company_id = :cid "
                    "      AND lower(email) = lower(:email) "
                    "      AND code_hash = :chash "
                    "      AND consumed_at IS NULL "
                    "      AND expires_at > NOW() "
                    "      AND failed_attempts < :max_att "
                    "    ORDER BY created_at DESC LIMIT 1"
                    ") "
                    "AND consumed_at IS NULL "
                    "AND expires_at > NOW() "
                    "AND failed_attempts < :max_att_outer "
                    "RETURNING id"
                ),
                {
                    "cid": ctx.company_id,
                    "email": norm_email,
                    "chash": code_hash,
                    "max_att": max_failed_attempts,
                    "max_att_outer": max_failed_attempts,
                },
            ).first()
            if consumed is not None:
                return True

            conn.execute(
                text(
                    "UPDATE public.customer_otp_codes "
                    "SET failed_attempts = failed_attempts + 1, "
                    "    consumed_at = CASE "
                    "        WHEN failed_attempts + 1 >= :max_att_lock THEN NOW() "
                    "        ELSE consumed_at "
                    "    END "
                    "WHERE id = ("
                    "    SELECT id FROM public.customer_otp_codes "
                    "    WHERE company_id = :cid_fail "
                    "      AND lower(email) = lower(:email_fail) "
                    "      AND consumed_at IS NULL "
                    "      AND expires_at > NOW() "
                    "    ORDER BY created_at DESC LIMIT 1"
                    ") "
                    "AND consumed_at IS NULL"
                ),
                {
                    "cid_fail": ctx.company_id,
                    "email_fail": norm_email,
                    "max_att_lock": max_failed_attempts,
                },
            )
        return False

    def list_orders(self, ctx: CompanyContext, customer_email: str) -> list[dict[str, Any]]:
        if not ctx.has_module(ModuleKey.COMMERCE):
            return []
        items, _total = self.list_orders_paginated(ctx, customer_email, page=1, page_size=50)
        return items

    def list_orders_paginated(
        self,
        ctx: CompanyContext,
        customer_email: str,
        *,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        if not ctx.has_module(ModuleKey.COMMERCE):
            return [], 0
        offset = (page - 1) * page_size
        with company_session(ctx) as conn:
            total_count = int(
                conn.execute(
                    text("SELECT COUNT(*) FROM orders WHERE lower(customer_email) = lower(:email)"),
                    {"email": customer_email},
                ).scalar_one()
            )
            order_rows = (
                conn.execute(
                    text(
                        "SELECT o.id, b.name AS branch_name, o.order_number, "
                        "o.status, o.payment_status, o.total_cents, o.refunded_cents, "
                        "o.currency, o.created_at "
                        "FROM orders o "
                        "JOIN branches b ON b.id = o.branch_id "
                        "WHERE lower(o.customer_email) = lower(:email) "
                        "ORDER BY o.created_at DESC, o.id ASC LIMIT :limit_val OFFSET :offset_val"
                    ),
                    {"email": customer_email, "limit_val": page_size, "offset_val": offset},
                )
                .mappings()
                .all()
            )
            if not order_rows:
                return [], total_count

            order_ids = [r["id"] for r in order_rows]

            item_rows = (
                conn.execute(
                    text(
                        "SELECT id, order_id, product_id, product_name, sku, quantity, "
                        "unit_price_cents "
                        "FROM order_items "
                        "WHERE order_id IN :oids "
                        "ORDER BY id ASC"
                    ).bindparams(bindparam("oids", expanding=True)),
                    {"oids": order_ids},
                )
                .mappings()
                .all()
            )

            refund_rows = (
                conn.execute(
                    text(
                        "SELECT order_id, amount_cents, reason, created_at "
                        "FROM order_refunds "
                        "WHERE order_id IN :oids "
                        "ORDER BY created_at DESC"
                    ).bindparams(bindparam("oids", expanding=True)),
                    {"oids": order_ids},
                )
                .mappings()
                .all()
            )

        items_by_order: dict[str, list[dict[str, Any]]] = {}
        for item in item_rows:
            oid_str = str(item["order_id"])
            items_by_order.setdefault(oid_str, []).append(
                {
                    "id": str(item["id"]),
                    "product_id": str(item["product_id"]) if item["product_id"] else None,
                    "product_name": str(item["product_name"]),
                    "sku": str(item["sku"]),
                    "quantity": int(item["quantity"]),
                    "unit_price_cents": int(item["unit_price_cents"]),
                }
            )

        refunds_by_order: dict[str, list[dict[str, Any]]] = {}
        for ref in refund_rows:
            oid_str = str(ref["order_id"])
            refunds_by_order.setdefault(oid_str, []).append(
                {
                    "amount_cents": int(ref["amount_cents"]),
                    "reason": str(ref["reason"]),
                    "created_at": ref["created_at"].isoformat(),
                }
            )

        result: list[dict[str, Any]] = []
        for row in order_rows:
            oid_str = str(row["id"])
            result.append(
                {
                    "id": oid_str,
                    "order_number": str(row["order_number"]),
                    "branch_name": str(row["branch_name"]),
                    "status": str(row["status"]),
                    "payment_status": str(row["payment_status"]),
                    "total_cents": int(row["total_cents"]),
                    "refunded_cents": int(row["refunded_cents"]),
                    "currency": str(row["currency"]),
                    "created_at": row["created_at"].isoformat(),
                    "items": items_by_order.get(oid_str, []),
                    "refunds": refunds_by_order.get(oid_str, []),
                }
            )
        return result, total_count

    def list_lookups(self, ctx: CompanyContext, customer_email: str) -> list[dict[str, Any]]:
        if not ctx.has_module(ModuleKey.LOOKUP):
            return []
        items, _total = self.list_lookups_paginated(ctx, customer_email, page=1, page_size=50)
        return items

    def list_lookups_paginated(
        self,
        ctx: CompanyContext,
        customer_email: str,
        *,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        if not ctx.has_module(ModuleKey.LOOKUP):
            return [], 0
        offset = (page - 1) * page_size
        with company_session(ctx) as conn:
            total_count = int(
                conn.execute(
                    text(
                        "SELECT COUNT(*) FROM lookup_orders lo "
                        "WHERE lower(lo.requester_email) = lower(:email) "
                        "  AND lo.payment_status = 'paid'"
                    ),
                    {"email": customer_email},
                ).scalar_one()
            )
            rows = (
                conn.execute(
                    text(
                        "SELECT lo.id, lo.record_code, lr.category, lr.subject_name, "
                        "lr.status_badge, lr.summary, lr.details_json, lo.fee_cents, "
                        "lo.unlocked_at, lo.created_at "
                        "FROM lookup_orders lo "
                        "JOIN lookup_records lr ON lr.record_code = lo.record_code "
                        "WHERE lower(lo.requester_email) = lower(:email) "
                        "  AND lo.payment_status = 'paid' "
                        "ORDER BY lo.created_at DESC, lo.id ASC LIMIT :limit_val OFFSET :offset_val"
                    ),
                    {"email": customer_email, "limit_val": page_size, "offset_val": offset},
                )
                .mappings()
                .all()
            )

        results: list[dict[str, Any]] = []
        for row in rows:
            raw_details = row["details_json"]
            if isinstance(raw_details, dict):
                details: dict[str, Any] = raw_details
            elif isinstance(raw_details, str):
                details = json.loads(raw_details)
            else:
                details = {}

            results.append(
                {
                    "id": str(row["id"]),
                    "record_code": str(row["record_code"]),
                    "category": str(row["category"]),
                    "subject_name": str(row["subject_name"]),
                    "status_badge": str(row["status_badge"]),
                    "summary": str(row["summary"]),
                    "details": details,
                    "fee_cents": int(row["fee_cents"]),
                    "unlocked_at": (
                        row["unlocked_at"].isoformat() if row["unlocked_at"] is not None else None
                    ),
                    "created_at": row["created_at"].isoformat(),
                }
            )
        return results, total_count
