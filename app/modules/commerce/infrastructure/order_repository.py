from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import text

from app.modules.accounting.infrastructure.repository import SqlAlchemyAccountingRepository
from app.organization.audit.infrastructure.repository import (
    SqlAlchemyAuditRepository,
    SqlAlchemyOutboxRepository,
)
from app.organization.branches.infrastructure.repository import SqlAlchemyBranchRepository
from app.platform.billing.infrastructure.repository import (
    SqlAlchemyBillingRepository,
    calculate_commission_cents,
)
from app.shared_kernel.domain.constants import (
    DEFAULT_CURRENCY,
    ModuleKey,
    OrderStatus,
    PaymentStatus,
)
from app.shared_kernel.domain.exceptions import ConflictError, NotFoundError, ValidationError
from app.shared_kernel.domain.value_objects import CompanyContext
from app.shared_kernel.infrastructure.db.session import company_session


def _parse_uuid(value: str, field_name: str) -> UUID:
    try:
        return UUID(value)
    except ValueError as exc:
        raise ValidationError(f"Invalid {field_name}: '{value}'") from exc


class SqlAlchemyOrderRepository:
    def create_order(
        self,
        ctx: CompanyContext,
        branch_id: str | None,
        customer_name: str,
        customer_email: str,
        items: list[dict[str, Any]],
    ) -> dict[str, Any]:
        if not items:
            raise ValidationError("Order must contain at least one item")
        resolved_branch = (
            _parse_uuid(branch_id, "branch_id")
            if branch_id
            else SqlAlchemyBranchRepository().get_default_branch_id(ctx)
        )
        parsed_items: list[tuple[UUID, int]] = []
        qty_by_product: dict[UUID, int] = {}
        for item in items:
            pid = _parse_uuid(str(item["product_id"]), "product_id")
            qty = int(item["quantity"])
            if qty < 1:
                raise ValidationError("Order item quantity must be at least 1")
            parsed_items.append((pid, qty))
            qty_by_product[pid] = qty_by_product.get(pid, 0) + qty

        order_id = uuid4()
        order_number = f"ORD-{ctx.slug[:4].upper()}-{str(order_id)[:6].upper()}"
        intent_id = f"pi_order_{str(uuid4())[:12]}"

        with company_session(ctx) as conn:
            prod_by_id: dict[UUID, Any] = {}
            has_branch_inv: dict[UUID, bool] = {}

            # Lock products and branch_inventory in deterministic UUID order to prevent deadlocks
            for pid in sorted(qty_by_product.keys()):
                needed_qty = qty_by_product[pid]
                prod = (
                    conn.execute(
                        text(
                            "SELECT id, name, sku, price_cents, stock_qty "
                            "FROM products WHERE id = :pid FOR UPDATE"
                        ),
                        {"pid": pid},
                    )
                    .mappings()
                    .first()
                )
                if not prod:
                    raise NotFoundError(f"Product {pid} not found")

                branch_inv = None
                if ctx.has_module(ModuleKey.INVENTORY):
                    branch_inv = (
                        conn.execute(
                            text(
                                "SELECT id, stock_qty FROM branch_inventory "
                                "WHERE branch_id = :bid AND product_id = :pid FOR UPDATE"
                            ),
                            {"bid": resolved_branch, "pid": pid},
                        )
                        .mappings()
                        .first()
                    )
                if branch_inv is not None and int(branch_inv["stock_qty"]) < needed_qty:
                    raise ValidationError(f"Insufficient branch stock for {prod['name']}")
                if int(prod["stock_qty"]) < needed_qty:
                    raise ValidationError(f"Insufficient stock for {prod['name']}")

                prod_by_id[pid] = prod
                has_branch_inv[pid] = branch_inv is not None

            total_cents = 0
            resolved: list[dict[str, Any]] = []
            for pid, qty in parsed_items:
                prod = prod_by_id[pid]
                total_cents += int(prod["price_cents"]) * qty
                resolved.append(
                    {
                        "id": uuid4(),
                        "product_id": prod["id"],
                        "product_name": prod["name"],
                        "sku": prod["sku"],
                        "quantity": qty,
                        "unit_price_cents": int(prod["price_cents"]),
                    }
                )

            conn.execute(
                text(
                    "INSERT INTO orders (id, company_id, branch_id, order_number, customer_email, "
                    "customer_name, status, payment_status, total_cents) "
                    "VALUES (:id, :cid, :bid, :num, :email, :cname, :st, :pst, :total)"
                ),
                {
                    "id": order_id,
                    "cid": ctx.company_id,
                    "bid": resolved_branch,
                    "num": order_number,
                    "email": customer_email.strip(),
                    "cname": customer_name.strip(),
                    "st": OrderStatus.PENDING_PAYMENT.value,
                    "pst": PaymentStatus.UNPAID.value,
                    "total": total_cents,
                },
            )
            for ri in resolved:
                conn.execute(
                    text(
                        "INSERT INTO order_items (id, company_id, order_id, product_id, "
                        "product_name, sku, quantity, unit_price_cents) "
                        "VALUES (:id, :cid, :oid, :pid, :pname, :sku, :qty, :price)"
                    ),
                    {
                        "id": ri["id"],
                        "cid": ctx.company_id,
                        "oid": order_id,
                        "pid": ri["product_id"],
                        "pname": ri["product_name"],
                        "sku": ri["sku"],
                        "qty": ri["quantity"],
                        "price": ri["unit_price_cents"],
                    },
                )
            for pid in sorted(qty_by_product.keys()):
                total_qty = qty_by_product[pid]
                conn.execute(
                    text("UPDATE products SET stock_qty = stock_qty - :qty WHERE id = :pid"),
                    {"qty": total_qty, "pid": pid},
                )
                if has_branch_inv[pid]:
                    conn.execute(
                        text(
                            "UPDATE branch_inventory "
                            "SET stock_qty = stock_qty - :qty_dec, updated_at = NOW() "
                            "WHERE branch_id = :bid AND product_id = :pid"
                        ),
                        {
                            "qty_dec": total_qty,
                            "bid": resolved_branch,
                            "pid": pid,
                        },
                    )

        return {
            "order_id": str(order_id),
            "branch_id": str(resolved_branch),
            "order_number": order_number,
            "intent_id": intent_id,
            "total_cents": total_cents,
            "currency": DEFAULT_CURRENCY,
            "status": OrderStatus.PENDING_PAYMENT.value,
            "payment_status": PaymentStatus.UNPAID.value,
            "customer_email": customer_email.strip(),
            "customer_name": customer_name.strip(),
            "version_lock": 1,
        }

    def list_orders(
        self, ctx: CompanyContext, branch_id: str | None = None
    ) -> list[dict[str, Any]]:
        query = (
            "SELECT o.id, o.branch_id, b.name AS branch_name, o.order_number, o.customer_email, "
            "o.customer_name, o.status, o.payment_status, o.total_cents, o.commission_cents, "
            "o.refunded_cents, o.currency, o.notes, o.version_lock, o.created_at "
            "FROM orders o JOIN branches b ON b.id = o.branch_id "
        )
        params: dict[str, Any] = {}
        if branch_id:
            query += "WHERE o.branch_id = :bid "
            params["bid"] = _parse_uuid(branch_id, "branch_id")
        query += "ORDER BY o.created_at DESC"
        with company_session(ctx) as conn:
            rows = conn.execute(text(query), params).mappings().all()
            return [
                {
                    **dict(r),
                    "id": str(r["id"]),
                    "branch_id": str(r["branch_id"]),
                    "version_lock": int(r["version_lock"]),
                    "created_at": r["created_at"].isoformat(),
                }
                for r in rows
            ]

    def list_orders_paginated(
        self,
        ctx: CompanyContext,
        branch_id: str | None = None,
        q: str | None = None,
        status: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        from_clause = "FROM orders o JOIN branches b ON b.id = o.branch_id "
        where_clauses = ["1=1"]
        params: dict[str, Any] = {}
        if branch_id:
            where_clauses.append("o.branch_id = :bid")
            params["bid"] = _parse_uuid(branch_id, "branch_id")
        clean_q = q.strip() if q else ""
        if clean_q:
            pattern = f"%{clean_q}%"
            where_clauses.append(
                "(o.order_number ILIKE :q_num OR o.customer_name ILIKE :q_name "
                "OR o.customer_email ILIKE :q_email)"
            )
            params["q_num"] = pattern
            params["q_name"] = pattern
            params["q_email"] = pattern
        clean_status = status.strip() if status else ""
        if clean_status:
            where_clauses.append("o.status = :st")
            params["st"] = clean_status

        where_sql = "WHERE " + " AND ".join(where_clauses)
        offset = (page - 1) * page_size
        with company_session(ctx) as conn:
            total_count = int(
                conn.execute(text(f"SELECT COUNT(*) {from_clause}{where_sql}"), params).scalar_one()
            )
            rows = (
                conn.execute(
                    text(
                        "SELECT o.id, o.branch_id, b.name AS branch_name, o.order_number, "
                        "o.customer_email, o.customer_name, o.status, o.payment_status, "
                        "o.total_cents, o.commission_cents, o.refunded_cents, o.currency, "
                        f"o.notes, o.version_lock, o.created_at {from_clause}{where_sql} "
                        "ORDER BY o.created_at DESC, o.id ASC LIMIT :limit_val OFFSET :offset_val"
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
                    "branch_id": str(r["branch_id"]),
                    "version_lock": int(r["version_lock"]),
                    "created_at": r["created_at"].isoformat(),
                }
                for r in rows
            ]
            return items, total_count

    def get_order_detail(self, ctx: CompanyContext, order_id: UUID) -> dict[str, Any]:
        with company_session(ctx) as conn:
            order = (
                conn.execute(
                    text(
                        "SELECT o.id, o.branch_id, b.name AS branch_name, o.order_number, "
                        "o.customer_email, o.customer_name, o.status, o.payment_status, "
                        "o.total_cents, o.commission_cents, o.refunded_cents, o.currency, "
                        "o.notes, o.version_lock, o.created_at, o.updated_at "
                        "FROM orders o JOIN branches b ON b.id = o.branch_id "
                        "WHERE o.id = :oid"
                    ),
                    {"oid": order_id},
                )
                .mappings()
                .first()
            )
            if not order:
                raise NotFoundError("Order not found")

            item_rows = (
                conn.execute(
                    text(
                        "SELECT id, product_id, product_name, sku, quantity, unit_price_cents "
                        "FROM order_items WHERE order_id = :oid ORDER BY product_name ASC"
                    ),
                    {"oid": order_id},
                )
                .mappings()
                .all()
            )
            refund_rows = (
                conn.execute(
                    text(
                        "SELECT id, order_id, branch_id, amount_cents, commission_reversal_cents, "
                        "reason, restock_items, refunded_by_email, created_at "
                        "FROM order_refunds WHERE order_id = :oid ORDER BY created_at DESC"
                    ),
                    {"oid": order_id},
                )
                .mappings()
                .all()
            )
            return {
                **dict(order),
                "id": str(order["id"]),
                "branch_id": str(order["branch_id"]),
                "version_lock": int(order["version_lock"]),
                "created_at": order["created_at"].isoformat(),
                "updated_at": order["updated_at"].isoformat(),
                "items": [
                    {
                        "id": str(i["id"]),
                        "product_id": str(i["product_id"]) if i["product_id"] else None,
                        "product_name": str(i["product_name"]),
                        "sku": str(i["sku"]),
                        "quantity": int(i["quantity"]),
                        "unit_price_cents": int(i["unit_price_cents"]),
                    }
                    for i in item_rows
                ],
                "refunds": [
                    {
                        "id": str(r["id"]),
                        "order_id": str(r["order_id"]),
                        "branch_id": str(r["branch_id"]),
                        "amount_cents": int(r["amount_cents"]),
                        "commission_reversal_cents": int(r["commission_reversal_cents"]),
                        "reason": str(r["reason"]),
                        "restock_items": bool(r["restock_items"]),
                        "refunded_by_email": str(r["refunded_by_email"]),
                        "created_at": r["created_at"].isoformat(),
                    }
                    for r in refund_rows
                ],
            }

    def get_order_branch_id(self, ctx: CompanyContext, order_id: UUID) -> str:
        with company_session(ctx) as conn:
            row = (
                conn.execute(
                    text("SELECT branch_id FROM orders WHERE id = :oid"),
                    {"oid": order_id},
                )
                .mappings()
                .first()
            )
            if not row:
                raise NotFoundError("Order not found")
            return str(row["branch_id"])

    def update_order_status(
        self,
        ctx: CompanyContext,
        order_id: UUID,
        status: str,
        notes: str | None = None,
        expected_version: int | None = None,
    ) -> dict[str, Any]:
        if status not in {s.value for s in OrderStatus}:
            raise ValidationError(f"Invalid order status '{status}'")
        params: dict[str, Any] = {"st": status, "notes": notes, "oid": order_id}
        where_sql = "WHERE id = :oid"
        if expected_version is not None:
            where_sql += " AND version_lock = :expected_version"
            params["expected_version"] = int(expected_version)

        with company_session(ctx) as conn:
            row = (
                conn.execute(
                    text(
                        "UPDATE orders SET status = :st, notes = COALESCE(:notes, notes), "
                        "version_lock = version_lock + 1, updated_at = NOW() "
                        f"{where_sql} "
                        "RETURNING id, order_number, status, payment_status, total_cents, "
                        "notes, version_lock"
                    ),
                    params,
                )
                .mappings()
                .first()
            )
            if not row:
                cur = (
                    conn.execute(
                        text("SELECT version_lock FROM orders WHERE id = :oid"),
                        {"oid": order_id},
                    )
                    .mappings()
                    .first()
                )
                if cur:
                    raise ConflictError(
                        f"Stale record version: expected v{expected_version}, "
                        f"current v{int(cur['version_lock'])} — reload and retry"
                    )
                raise NotFoundError("Order not found")
            return {**dict(row), "id": str(row["id"]), "version_lock": int(row["version_lock"])}

    def list_order_refunds(self, ctx: CompanyContext, order_id: UUID) -> list[dict[str, Any]]:
        with company_session(ctx) as conn:
            rows = (
                conn.execute(
                    text(
                        "SELECT id, order_id, branch_id, amount_cents, commission_reversal_cents, "
                        "reason, restock_items, refunded_by_email, created_at "
                        "FROM order_refunds "
                        "WHERE order_id = :oid "
                        "ORDER BY created_at DESC"
                    ),
                    {"oid": order_id},
                )
                .mappings()
                .all()
            )
            return [
                {
                    "id": str(r["id"]),
                    "order_id": str(r["order_id"]),
                    "branch_id": str(r["branch_id"]),
                    "amount_cents": int(r["amount_cents"]),
                    "commission_reversal_cents": int(r["commission_reversal_cents"]),
                    "reason": str(r["reason"]),
                    "restock_items": bool(r["restock_items"]),
                    "refunded_by_email": str(r["refunded_by_email"]),
                    "created_at": r["created_at"].isoformat(),
                }
                for r in rows
            ]

    def refund_order(
        self,
        ctx: CompanyContext,
        order_id: UUID,
        amount_cents: int,
        reason: str,
        restock_items: bool,
        refunded_by_email: str,
        actor_role: str = "",
    ) -> dict[str, Any]:
        if amount_cents <= 0:
            raise ValidationError("Refund amount must be greater than zero")
        clean_reason = reason.strip()
        if len(clean_reason) < 3:
            raise ValidationError("Refund reason must be at least 3 characters")

        today_date = datetime.now(UTC).date()
        period_month = today_date.strftime("%Y-%m")
        refund_id = uuid4()

        with company_session(ctx) as conn:
            order = (
                conn.execute(
                    text(
                        "SELECT o.id, o.branch_id, b.name AS branch_name, o.order_number, "
                        "o.customer_email, o.status, o.payment_status, o.total_cents, "
                        "o.refunded_cents, o.currency "
                        "FROM orders o JOIN branches b ON b.id = o.branch_id "
                        "WHERE o.id = :oid FOR UPDATE OF o"
                    ),
                    {"oid": order_id},
                )
                .mappings()
                .first()
            )
            if not order:
                raise NotFoundError("Order not found")

            if order["status"] == OrderStatus.CANCELLED.value:
                raise ValidationError("Cancelled orders cannot be refunded")

            if order["payment_status"] not in (
                PaymentStatus.PAID.value,
                PaymentStatus.PARTIALLY_REFUNDED.value,
            ):
                raise ValidationError("Only paid or partially refunded orders can be refunded")

            total_cents = int(order["total_cents"])
            already_refunded = int(order["refunded_cents"])
            remaining = total_cents - already_refunded
            if amount_cents > remaining:
                raise ValidationError(
                    f"Refund amount ({amount_cents}) exceeds remaining refundable balance "
                    f"({remaining})"
                )

            comm_reversal = calculate_commission_cents(amount_cents)
            new_refunded = already_refunded + amount_cents
            is_full = new_refunded == total_cents
            actual_restock = bool(restock_items and is_full)
            new_pst = (
                PaymentStatus.REFUNDED.value if is_full else PaymentStatus.PARTIALLY_REFUNDED.value
            )
            new_ost = OrderStatus.REFUNDED.value if is_full else str(order["status"])

            refund_row = (
                conn.execute(
                    text(
                        "INSERT INTO order_refunds "
                        "(id, company_id, order_id, branch_id, amount_cents, "
                        "commission_reversal_cents, reason, restock_items, refunded_by_email) "
                        "VALUES (:id, :cid, :oid, :bid, :amt, "
                        ":comm_rev, :reason, :restock, :email) "
                        "RETURNING id, order_id, branch_id, amount_cents, "
                        "commission_reversal_cents, reason, restock_items, refunded_by_email, "
                        "created_at"
                    ),
                    {
                        "id": refund_id,
                        "cid": ctx.company_id,
                        "oid": order_id,
                        "bid": order["branch_id"],
                        "amt": amount_cents,
                        "comm_rev": comm_reversal,
                        "reason": clean_reason,
                        "restock": actual_restock,
                        "email": refunded_by_email,
                    },
                )
                .mappings()
                .one()
            )

            updated_order = (
                conn.execute(
                    text(
                        "UPDATE orders SET refunded_cents = :rc, payment_status = :pst, "
                        "status = :ost, version_lock = version_lock + 1, updated_at = NOW() "
                        "WHERE id = :oid RETURNING version_lock"
                    ),
                    {"rc": new_refunded, "pst": new_pst, "ost": new_ost, "oid": order_id},
                )
                .mappings()
                .one()
            )
            new_version_lock = int(updated_order["version_lock"])

            if actual_restock:
                order_items = (
                    conn.execute(
                        text(
                            "SELECT product_id, quantity FROM order_items "
                            "WHERE order_id = :oid AND product_id IS NOT NULL "
                            "ORDER BY product_id ASC"
                        ),
                        {"oid": order_id},
                    )
                    .mappings()
                    .all()
                )
                for item in order_items:
                    restock_qty = int(item["quantity"])
                    conn.execute(
                        text("UPDATE products SET stock_qty = stock_qty + :qty WHERE id = :pid"),
                        {"qty": restock_qty, "pid": item["product_id"]},
                    )
                    if ctx.has_module(ModuleKey.INVENTORY):
                        conn.execute(
                            text(
                                "INSERT INTO branch_inventory "
                                "(id, company_id, branch_id, product_id, stock_qty, updated_at) "
                                "VALUES (:id, :cid, :bid, :pid, :qty, NOW()) "
                                "ON CONFLICT (branch_id, product_id) "
                                "DO UPDATE SET "
                                "stock_qty = branch_inventory.stock_qty + EXCLUDED.stock_qty, "
                                "updated_at = NOW()"
                            ),
                            {
                                "id": uuid4(),
                                "cid": ctx.company_id,
                                "bid": order["branch_id"],
                                "pid": item["product_id"],
                                "qty": restock_qty,
                            },
                        )

            order_branch_uuid = UUID(str(order["branch_id"]))
            branch_name = str(order["branch_name"])
            order_number = str(order["order_number"])
            customer_email = str(order["customer_email"])
            currency = str(order["currency"])

            journal_lines: list[tuple[str, int, int, str]] = [
                ("4900", amount_cents, 0, f"Customer refund {order_number}"),
                ("1120", 0, amount_cents, f"Cash refund payout {order_number}"),
            ]
            if comm_reversal > 0:
                journal_lines.append(
                    ("2150", comm_reversal, 0, "Reversal of 1% commission payable")
                )
                journal_lines.append(
                    ("5200", 0, comm_reversal, "Reversal of 1% commission expense")
                )

            journal_res: dict[str, Any] | None = None
            if ctx.has_module(ModuleKey.ACCOUNTING):
                journal_res = SqlAlchemyAccountingRepository().post_balanced_journal(
                    ctx=ctx,
                    branch_id=order_branch_uuid,
                    reference_type="commerce_order_refund",
                    reference_id=refund_id,
                    description=f"Order {order_number} refund ({new_pst}): {clean_reason}",
                    lines=journal_lines,
                    entry_date=today_date,
                    conn=conn,
                )

            email_subject = f"[{ctx.name}] Refund Processed for Order {order_number}"
            email_body = (
                f"A refund of ${amount_cents / 100:.2f} {currency} has been processed for "
                f"order {order_number} ({branch_name}).\n"
                f"Payment status: {new_pst}\n"
                f"Total refunded: ${new_refunded / 100:.2f} / "
                f"${total_cents / 100:.2f} {currency}\n"
                f"Reason: {clean_reason}\n"
            )

            SqlAlchemyAuditRepository().record_event(
                ctx=ctx,
                actor_email=refunded_by_email,
                actor_role=actor_role,
                action="order.refund",
                resource_type="order",
                resource_id=str(order_id),
                metadata={
                    "refund_id": str(refund_id),
                    "order_number": order_number,
                    "amount_cents": amount_cents,
                    "commission_reversal_cents": comm_reversal,
                    "restock_items": actual_restock,
                    "payment_status": new_pst,
                    "reason": clean_reason,
                },
                branch_id=order_branch_uuid,
                conn=conn,
            )
            SqlAlchemyOutboxRepository().enqueue_event(
                ctx=ctx,
                aggregate_type="order",
                aggregate_id=str(order_id),
                event_type="email.order_refund",
                payload={
                    "to_email": customer_email,
                    "subject": email_subject,
                    "body_text": email_body,
                    "order_id": str(order_id),
                    "order_number": order_number,
                    "refund_id": str(refund_id),
                },
                conn=conn,
            )

            refund_dict = {
                "id": str(refund_row["id"]),
                "order_id": str(refund_row["order_id"]),
                "branch_id": str(refund_row["branch_id"]),
                "amount_cents": int(refund_row["amount_cents"]),
                "commission_reversal_cents": int(refund_row["commission_reversal_cents"]),
                "reason": str(refund_row["reason"]),
                "restock_items": bool(refund_row["restock_items"]),
                "refunded_by_email": str(refund_row["refunded_by_email"]),
                "created_at": refund_row["created_at"].isoformat(),
            }

        SqlAlchemyBillingRepository().record_commission_accrual(
            company_id=ctx.company_id,
            branch_id=order_branch_uuid,
            branch_name=branch_name,
            order_id=order_id,
            order_number=order_number,
            entry_type="refund_reversal",
            gross_amount_cents=amount_cents,
            billing_month=period_month,
        )

        return {
            "refund": refund_dict,
            "order": {
                "id": str(order_id),
                "order_number": order_number,
                "status": new_ost,
                "payment_status": new_pst,
                "total_cents": total_cents,
                "refunded_cents": new_refunded,
                "version_lock": new_version_lock,
            },
            "commission_reversal_cents": comm_reversal,
            "journal": journal_res,
        }
