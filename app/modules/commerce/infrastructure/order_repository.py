from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Connection, bindparam, text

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
    PLATFORM_COMMISSION_RATE_BPS,
    ModuleKey,
    OrderStatus,
    PaymentEventType,
    PaymentStatus,
)
from app.shared_kernel.domain.exceptions import ConflictError, NotFoundError, ValidationError
from app.shared_kernel.domain.value_objects import CompanyContext
from app.shared_kernel.infrastructure.db.pg_introspection import table_exists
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

    def settle_order_from_webhook(
        self,
        ctx: CompanyContext,
        order_id: UUID,
        *,
        event_type: str,
        commission_rate_bps: int = PLATFORM_COMMISSION_RATE_BPS,
        conn: Connection | None = None,
    ) -> dict[str, Any]:
        def _settle(active_conn: Connection) -> dict[str, Any]:
            order = (
                active_conn.execute(
                    text(
                        "SELECT id, branch_id, order_number, customer_email, customer_name, "
                        "total_cents, refunded_cents, currency "
                        "FROM orders WHERE id = :oid FOR UPDATE"
                    ),
                    {"oid": order_id},
                )
                .mappings()
                .first()
            )
            if not order:
                raise NotFoundError("Order not found in company schema")

            total_cents = int(order["total_cents"])
            already_refunded = int(order["refunded_cents"])
            ledger_amount = total_cents
            comm_cents = calculate_commission_cents(total_cents, commission_rate_bps)

            if event_type == PaymentEventType.SUCCEEDED.value:
                ost, pst, lst = OrderStatus.PAID.value, PaymentStatus.PAID.value, "captured"
                active_conn.execute(
                    text(
                        "UPDATE orders SET status = :ost, payment_status = :pst, "
                        "commission_cents = :comm, updated_at = NOW() WHERE id = :oid"
                    ),
                    {"ost": ost, "pst": pst, "comm": comm_cents, "oid": order_id},
                )
            elif event_type == PaymentEventType.REFUNDED.value:
                refundable = max(total_cents - already_refunded, 0)
                if refundable <= 0:
                    raise ValidationError("Order is already fully refunded")
                ledger_amount = refundable
                comm_cents = calculate_commission_cents(refundable, commission_rate_bps)
                ost, pst, lst = (
                    OrderStatus.REFUNDED.value,
                    PaymentStatus.REFUNDED.value,
                    "refunded",
                )
                active_conn.execute(
                    text(
                        "UPDATE orders SET status = :ost, payment_status = :pst, "
                        "refunded_cents = :rc, updated_at = NOW() WHERE id = :oid"
                    ),
                    {"ost": ost, "pst": pst, "rc": total_cents, "oid": order_id},
                )
            else:
                ost, pst, lst = (
                    OrderStatus.PENDING_PAYMENT.value,
                    PaymentStatus.FAILED.value,
                    "failed",
                )
                comm_cents = 0
                active_conn.execute(
                    text(
                        "UPDATE orders SET status = :ost, payment_status = :pst, "
                        "commission_cents = :comm, updated_at = NOW() WHERE id = :oid"
                    ),
                    {"ost": ost, "pst": pst, "comm": comm_cents, "oid": order_id},
                )

            return {
                "order_id": str(order_id),
                "branch_id": str(order["branch_id"]),
                "order_number": str(order["order_number"]),
                "customer_email": str(order["customer_email"]),
                "customer_name": str(order["customer_name"]),
                "total_cents": total_cents,
                "ledger_amount": ledger_amount,
                "currency": str(order["currency"]),
                "order_status": ost,
                "payment_status": pst,
                "ledger_status": lst,
                "commission_cents": comm_cents,
            }

        if conn is not None:
            return _settle(conn)
        with company_session(ctx) as session_conn:
            return _settle(session_conn)

    def aggregate_orders_for_billing(
        self,
        ctx: CompanyContext,
        *,
        period_start: datetime,
        period_end: datetime,
        conn: Connection | None = None,
    ) -> dict[str, Any]:
        def _aggregate(active_conn: Connection) -> dict[str, Any]:
            if not table_exists(active_conn, ctx.schema_name, "orders"):
                return {
                    "gross_sales_cents": 0,
                    "refunds_cents": 0,
                    "net_sales_cents": 0,
                    "by_branch": [],
                }

            refunds_exists = table_exists(active_conn, ctx.schema_name, "order_refunds")

            order_rows = (
                active_conn.execute(
                    text(
                        "SELECT branch_id, COALESCE(SUM(total_cents), 0) AS gross_cents "
                        "FROM orders "
                        "WHERE payment_status IN ('paid', 'partially_refunded', 'refunded') "
                        "AND created_at >= :p_start AND created_at < :p_end "
                        "GROUP BY branch_id"
                    ),
                    {"p_start": period_start, "p_end": period_end},
                )
                .mappings()
                .all()
            )

            refund_by_branch: dict[str, int] = {}
            if refunds_exists:
                ref_rows = (
                    active_conn.execute(
                        text(
                            "SELECT branch_id, COALESCE(SUM(amount_cents), 0) AS refund_cents "
                            "FROM order_refunds "
                            "WHERE created_at >= :r_start AND created_at < :r_end "
                            "GROUP BY branch_id"
                        ),
                        {"r_start": period_start, "r_end": period_end},
                    )
                    .mappings()
                    .all()
                )
                for rr in ref_rows:
                    refund_by_branch[str(rr["branch_id"])] = int(rr["refund_cents"])

                webhook_ref_rows = (
                    active_conn.execute(
                        text(
                            "SELECT o.branch_id, "
                            "COALESCE("
                            "    SUM("
                            "        GREATEST("
                            "            o.refunded_cents - COALESCE("
                            "                ("
                            "                    SELECT SUM(r.amount_cents) "
                            "                    FROM order_refunds r "
                            "                    WHERE r.order_id = o.id"
                            "                ), "
                            "                0"
                            "            ), "
                            "            0"
                            "        )"
                            "    ), "
                            "    0"
                            ") AS refund_cents "
                            "FROM orders o "
                            "WHERE o.refunded_cents > 0 "
                            "AND o.updated_at >= :wr_start AND o.updated_at < :wr_end "
                            "GROUP BY o.branch_id"
                        ),
                        {"wr_start": period_start, "wr_end": period_end},
                    )
                    .mappings()
                    .all()
                )
                for wr in webhook_ref_rows:
                    bkey = str(wr["branch_id"])
                    refund_by_branch[bkey] = refund_by_branch.get(bkey, 0) + int(wr["refund_cents"])
            else:
                direct_ref_rows = (
                    active_conn.execute(
                        text(
                            "SELECT branch_id, COALESCE(SUM(refunded_cents), 0) AS refund_cents "
                            "FROM orders "
                            "WHERE refunded_cents > 0 "
                            "AND updated_at >= :wr_start AND updated_at < :wr_end "
                            "GROUP BY branch_id"
                        ),
                        {"wr_start": period_start, "wr_end": period_end},
                    )
                    .mappings()
                    .all()
                )
                for dr in direct_ref_rows:
                    refund_by_branch[str(dr["branch_id"])] = int(dr["refund_cents"])

            branch_map: dict[str, dict[str, Any]] = {}
            gross_total = 0
            for row in order_rows:
                bkey = str(row["branch_id"])
                g_cents = int(row["gross_cents"])
                gross_total += g_cents
                branch_map[bkey] = {
                    "branch_id": bkey,
                    "gross_sales_cents": g_cents,
                    "refunds_cents": 0,
                }

            refunds_total = 0
            for bkey, r_cents in refund_by_branch.items():
                refunds_total += r_cents
                if bkey not in branch_map:
                    branch_map[bkey] = {
                        "branch_id": bkey,
                        "gross_sales_cents": 0,
                        "refunds_cents": 0,
                    }
                branch_map[bkey]["refunds_cents"] += r_cents

            net_total = max(gross_total - refunds_total, 0)
            return {
                "gross_sales_cents": gross_total,
                "refunds_cents": refunds_total,
                "net_sales_cents": net_total,
                "by_branch": list(branch_map.values()),
            }

        if conn is not None:
            return _aggregate(conn)
        with company_session(ctx) as session_conn:
            return _aggregate(session_conn)

    def list_customer_orders_with_items_and_refunds_paginated(
        self,
        ctx: CompanyContext,
        *,
        customer_email: str,
        page: int = 1,
        page_size: int = 50,
        conn: Connection | None = None,
    ) -> tuple[list[dict[str, Any]], int]:
        offset = (page - 1) * page_size

        def _query(active_conn: Connection) -> tuple[list[dict[str, Any]], int]:
            if not table_exists(active_conn, ctx.schema_name, "orders"):
                return [], 0
            total_count = int(
                active_conn.execute(
                    text("SELECT COUNT(*) FROM orders WHERE lower(customer_email) = lower(:email)"),
                    {"email": customer_email},
                ).scalar_one()
            )
            order_rows = (
                active_conn.execute(
                    text(
                        "SELECT id, branch_id, order_number, status, payment_status, "
                        "total_cents, refunded_cents, currency, created_at "
                        "FROM orders "
                        "WHERE lower(customer_email) = lower(:email) "
                        "ORDER BY created_at DESC, id ASC LIMIT :limit_val OFFSET :offset_val"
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
                active_conn.execute(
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
                if table_exists(active_conn, ctx.schema_name, "order_items")
                else []
            )
            refund_rows = (
                active_conn.execute(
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
                if table_exists(active_conn, ctx.schema_name, "order_refunds")
                else []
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
                        "branch_id": str(row["branch_id"]) if row["branch_id"] else None,
                        "order_number": str(row["order_number"]),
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

        if conn is not None:
            return _query(conn)
        with company_session(ctx) as session_conn:
            return _query(session_conn)

    def count_order_summary(
        self,
        ctx: CompanyContext,
        *,
        conn: Connection | None = None,
    ) -> dict[str, int]:
        def _query(active_conn: Connection) -> dict[str, int]:
            if not table_exists(active_conn, ctx.schema_name, "orders"):
                return {"orders": 0, "paid_orders": 0, "revenue_cents": 0}
            row = (
                active_conn.execute(
                    text(
                        """
                        SELECT
                            COUNT(*) AS order_count,
                            COUNT(*) FILTER (
                                WHERE payment_status IN ('paid', 'partially_refunded')
                            ) AS paid_order_count,
                            COALESCE(
                                SUM(GREATEST(total_cents - refunded_cents, 0))
                                    FILTER (
                                        WHERE payment_status IN ('paid', 'partially_refunded')
                                    ),
                                0
                            ) AS revenue_cents
                        FROM orders
                        """
                    )
                )
                .mappings()
                .one()
            )
            return {
                "orders": int(row["order_count"]),
                "paid_orders": int(row["paid_order_count"]),
                "revenue_cents": int(row["revenue_cents"]),
            }

        if conn is not None:
            return _query(conn)
        with company_session(ctx) as session_conn:
            return _query(session_conn)
