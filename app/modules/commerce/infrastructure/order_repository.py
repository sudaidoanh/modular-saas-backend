from __future__ import annotations

from contextlib import nullcontext
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Connection, func, or_, select, update
from sqlalchemy.sql.elements import ColumnElement

from app.modules.accounting import public as accounting_public
from app.modules.commerce.domain.entities import OrderLineInput
from app.modules.commerce.domain.rules import compute_order_totals
from app.modules.commerce.infrastructure.models import (
    OrderItemModel,
    OrderModel,
    OrderRefundModel,
    ProductModel,
)
from app.modules.inventory import public as inventory_public
from app.organization.audit import public as audit_public
from app.organization.branches import public as branches_public
from app.platform.billing import public as billing_public
from app.shared_kernel.domain.constants import (
    DEFAULT_CURRENCY,
    PLATFORM_COMMISSION_RATE_BPS,
    ModuleKey,
    OrderStatus,
    PaymentEventType,
    PaymentStatus,
)
from app.shared_kernel.domain.exceptions import ConflictError, NotFoundError, ValidationError
from app.shared_kernel.domain.ports import TransactionHandle
from app.shared_kernel.domain.value_objects import CompanyContext
from app.shared_kernel.infrastructure.db.orm import orm_session
from app.shared_kernel.infrastructure.db.pg_introspection import table_exists
from app.shared_kernel.infrastructure.db.session import (
    company_read_only_session,
    company_session,
    narrow_connection,
)


def _parse_uuid(value: str, field_name: str) -> UUID:
    try:
        return UUID(value)
    except ValueError as exc:
        raise ValidationError(f"Invalid {field_name}: '{value}'") from exc


def _resolve_default_branch_id(ctx: CompanyContext, conn: Connection) -> UUID:
    default_branch = branches_public.get_default_branch(ctx, conn=conn)
    if default_branch is None:
        raise ValidationError("Company has no active branches configured")
    return UUID(str(default_branch["id"]))


class SqlAlchemyOrderRepository:
    @staticmethod
    def _serialize_order_summary(model: OrderModel, branch_name: str) -> dict[str, Any]:
        return {
            "id": str(model.id),
            "branch_id": str(model.branch_id),
            "branch_name": branch_name,
            "order_number": str(model.order_number),
            "customer_email": str(model.customer_email),
            "customer_name": str(model.customer_name),
            "status": str(model.status),
            "payment_status": str(model.payment_status),
            "total_cents": int(model.total_cents),
            "commission_cents": int(model.commission_cents),
            "refunded_cents": int(model.refunded_cents),
            "currency": str(model.currency),
            "notes": str(model.notes),
            "version_lock": int(model.version_lock),
            "created_at": model.created_at.isoformat(),
        }

    @staticmethod
    def _serialize_refund(model: OrderRefundModel) -> dict[str, Any]:
        return {
            "id": str(model.id),
            "order_id": str(model.order_id),
            "branch_id": str(model.branch_id),
            "amount_cents": int(model.amount_cents),
            "commission_reversal_cents": int(model.commission_reversal_cents),
            "reason": str(model.reason),
            "restock_items": bool(model.restock_items),
            "refunded_by_email": str(model.refunded_by_email),
            "created_at": model.created_at.isoformat(),
        }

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
        explicit_branch = _parse_uuid(branch_id, "branch_id") if branch_id else None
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
        clean_email = customer_email.strip()
        clean_name = customer_name.strip()

        with company_session(ctx) as conn:
            resolved_branch = explicit_branch or _resolve_default_branch_id(ctx, conn)
            db = orm_session(conn)
            prod_by_id: dict[UUID, ProductModel] = {}
            sorted_pids = sorted(qty_by_product.keys())

            # Lock products in deterministic UUID order to prevent deadlocks
            for pid in sorted_pids:
                needed_qty = qty_by_product[pid]
                prod = db.scalar(
                    select(ProductModel).where(ProductModel.id == pid).with_for_update()
                )
                if prod is None:
                    raise NotFoundError(f"Product {pid} not found")
                if int(prod.stock_qty) < needed_qty:
                    raise ValidationError(f"Insufficient stock for {prod.name}")
                prod_by_id[pid] = prod

            synced_totals: dict[UUID, int] = {}
            if ctx.has_module(ModuleKey.INVENTORY):
                synced_totals = inventory_public.reserve_branch_stock(
                    ctx,
                    branch_id=resolved_branch,
                    items=[(pid, qty_by_product[pid]) for pid in sorted_pids],
                    product_names={pid: str(prod_by_id[pid].name) for pid in sorted_pids},
                    conn=conn,
                )

            order_lines: list[OrderLineInput] = []
            resolved_items: list[OrderItemModel] = []
            for pid, qty in parsed_items:
                prod = prod_by_id[pid]
                unit_price_cents = int(prod.price_cents)
                order_lines.append(
                    OrderLineInput(
                        product_id=prod.id,
                        quantity=qty,
                        unit_price_cents=unit_price_cents,
                    )
                )
                resolved_items.append(
                    OrderItemModel(
                        id=uuid4(),
                        company_id=ctx.company_id,
                        order_id=order_id,
                        product_id=prod.id,
                        product_name=str(prod.name),
                        sku=str(prod.sku),
                        quantity=qty,
                        unit_price_cents=unit_price_cents,
                    )
                )
            order_totals = compute_order_totals(order_lines)
            total_cents = order_totals.subtotal_cents

            db.add(
                OrderModel(
                    id=order_id,
                    company_id=ctx.company_id,
                    branch_id=resolved_branch,
                    order_number=order_number,
                    customer_email=clean_email,
                    customer_name=clean_name,
                    status=OrderStatus.PENDING_PAYMENT.value,
                    payment_status=PaymentStatus.UNPAID.value,
                    total_cents=total_cents,
                )
            )
            db.flush()
            for item_model in resolved_items:
                db.add(item_model)
            db.flush()

            for pid in sorted_pids:
                total_qty = qty_by_product[pid]
                if pid in synced_totals:
                    db.execute(
                        update(ProductModel)
                        .where(ProductModel.id == pid)
                        .values(stock_qty=synced_totals[pid])
                    )
                else:
                    db.execute(
                        update(ProductModel)
                        .where(ProductModel.id == pid)
                        .values(stock_qty=ProductModel.stock_qty - total_qty)
                    )

            audit_public.record_audit_event(
                ctx=ctx,
                actor_email=clean_email,
                actor_role="customer",
                action="order.create",
                resource_type="order",
                resource_id=str(order_id),
                metadata={
                    "order_number": order_number,
                    "total_cents": total_cents,
                    "item_count": len(resolved_items),
                },
                branch_id=resolved_branch,
                conn=conn,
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
            "customer_email": clean_email,
            "customer_name": clean_name,
            "version_lock": 1,
        }

    def list_orders(
        self, ctx: CompanyContext, branch_id: str | None = None
    ) -> list[dict[str, Any]]:
        stmt = select(OrderModel)
        if branch_id:
            stmt = stmt.where(OrderModel.branch_id == _parse_uuid(branch_id, "branch_id"))
        stmt = stmt.order_by(OrderModel.created_at.desc())
        with company_read_only_session(ctx) as conn:
            models = orm_session(conn).scalars(stmt).all()
            branch_ids = [m.branch_id for m in models]
            branches_by_id = (
                branches_public.get_branches_by_ids(ctx, branch_ids, conn=conn)
                if branch_ids
                else {}
            )
            return [
                self._serialize_order_summary(
                    m,
                    str(branches_by_id[m.branch_id]["name"])
                    if m.branch_id in branches_by_id
                    else "",
                )
                for m in models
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
        conditions: list[ColumnElement[bool]] = []
        if branch_id:
            conditions.append(OrderModel.branch_id == _parse_uuid(branch_id, "branch_id"))
        clean_q = q.strip() if q else ""
        if clean_q:
            pattern = f"%{clean_q}%"
            conditions.append(
                or_(
                    OrderModel.order_number.ilike(pattern),
                    OrderModel.customer_name.ilike(pattern),
                    OrderModel.customer_email.ilike(pattern),
                )
            )
        clean_status = status.strip() if status else ""
        if clean_status:
            conditions.append(OrderModel.status == clean_status)

        offset = (page - 1) * page_size
        with company_read_only_session(ctx) as conn:
            db = orm_session(conn)
            total_count = int(
                db.scalar(select(func.count()).select_from(OrderModel).where(*conditions)) or 0
            )
            models = db.scalars(
                select(OrderModel)
                .where(*conditions)
                .order_by(OrderModel.created_at.desc(), OrderModel.id.asc())
                .limit(page_size)
                .offset(offset)
            ).all()
            branch_ids = [m.branch_id for m in models]
            branches_by_id = (
                branches_public.get_branches_by_ids(ctx, branch_ids, conn=conn)
                if branch_ids
                else {}
            )
            items = [
                self._serialize_order_summary(
                    m,
                    str(branches_by_id[m.branch_id]["name"])
                    if m.branch_id in branches_by_id
                    else "",
                )
                for m in models
            ]
            return items, total_count

    def get_order_detail(self, ctx: CompanyContext, order_id: UUID) -> dict[str, Any]:
        with company_read_only_session(ctx) as conn:
            db = orm_session(conn)
            order = db.scalar(select(OrderModel).where(OrderModel.id == order_id))
            if order is None:
                raise NotFoundError("Order not found")

            branch = branches_public.get_branch_by_id(ctx, order.branch_id, conn=conn)
            branch_name = str(branch["name"]) if branch else ""

            item_models = db.scalars(
                select(OrderItemModel)
                .where(OrderItemModel.order_id == order_id)
                .order_by(OrderItemModel.product_name.asc())
            ).all()
            refund_models = db.scalars(
                select(OrderRefundModel)
                .where(OrderRefundModel.order_id == order_id)
                .order_by(OrderRefundModel.created_at.desc())
            ).all()

            return {
                **self._serialize_order_summary(order, branch_name),
                "updated_at": order.updated_at.isoformat(),
                "items": [
                    {
                        "id": str(i.id),
                        "product_id": str(i.product_id) if i.product_id else None,
                        "product_name": str(i.product_name),
                        "sku": str(i.sku),
                        "quantity": int(i.quantity),
                        "unit_price_cents": int(i.unit_price_cents),
                    }
                    for i in item_models
                ],
                "refunds": [self._serialize_refund(r) for r in refund_models],
            }

    def get_order_branch_id(self, ctx: CompanyContext, order_id: UUID) -> str:
        with company_read_only_session(ctx) as conn:
            bid = orm_session(conn).scalar(
                select(OrderModel.branch_id).where(OrderModel.id == order_id)
            )
            if bid is None:
                raise NotFoundError("Order not found")
            return str(bid)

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

        values: dict[str, Any] = {
            "status": status,
            "version_lock": OrderModel.version_lock + 1,
            "updated_at": func.now(),
        }
        if notes is not None:
            values["notes"] = notes

        upd_stmt = update(OrderModel).where(OrderModel.id == order_id)
        if expected_version is not None:
            upd_stmt = upd_stmt.where(OrderModel.version_lock == int(expected_version))

        with company_session(ctx) as conn:
            db = orm_session(conn)
            updated = db.scalar(
                upd_stmt.values(**values).returning(OrderModel),
                execution_options={"populate_existing": True},
            )
            if updated is None:
                cur_ver = db.scalar(
                    select(OrderModel.version_lock).where(OrderModel.id == order_id)
                )
                if cur_ver is not None:
                    raise ConflictError(
                        f"Stale record version: expected v{expected_version}, "
                        f"current v{int(cur_ver)} — reload and retry"
                    )
                raise NotFoundError("Order not found")
            return {
                "id": str(updated.id),
                "order_number": str(updated.order_number),
                "status": str(updated.status),
                "payment_status": str(updated.payment_status),
                "total_cents": int(updated.total_cents),
                "notes": str(updated.notes),
                "version_lock": int(updated.version_lock),
            }

    def list_order_refunds(self, ctx: CompanyContext, order_id: UUID) -> list[dict[str, Any]]:
        with company_read_only_session(ctx) as conn:
            models = (
                orm_session(conn)
                .scalars(
                    select(OrderRefundModel)
                    .where(OrderRefundModel.order_id == order_id)
                    .order_by(OrderRefundModel.created_at.desc())
                )
                .all()
            )
            return [self._serialize_refund(r) for r in models]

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
            db = orm_session(conn)
            order = db.scalar(select(OrderModel).where(OrderModel.id == order_id).with_for_update())
            if order is None:
                raise NotFoundError("Order not found")

            if order.status == OrderStatus.CANCELLED.value:
                raise ValidationError("Cancelled orders cannot be refunded")

            if order.payment_status not in (
                PaymentStatus.PAID.value,
                PaymentStatus.PARTIALLY_REFUNDED.value,
            ):
                raise ValidationError("Only paid or partially refunded orders can be refunded")

            total_cents = int(order.total_cents)
            already_refunded = int(order.refunded_cents)
            remaining = total_cents - already_refunded
            if amount_cents > remaining:
                raise ValidationError(
                    f"Refund amount ({amount_cents}) exceeds remaining refundable balance "
                    f"({remaining})"
                )

            order_branch_uuid = order.branch_id
            branch = branches_public.get_branch_by_id(ctx, order_branch_uuid, conn=conn)
            branch_name = str(branch["name"]) if branch else ""

            comm_reversal = billing_public.calculate_commission_cents(amount_cents)
            new_refunded = already_refunded + amount_cents
            is_full = new_refunded == total_cents
            actual_restock = bool(restock_items and is_full)
            new_pst = (
                PaymentStatus.REFUNDED.value if is_full else PaymentStatus.PARTIALLY_REFUNDED.value
            )
            new_ost = OrderStatus.REFUNDED.value if is_full else str(order.status)

            refund_model = OrderRefundModel(
                id=refund_id,
                company_id=ctx.company_id,
                order_id=order_id,
                branch_id=order_branch_uuid,
                amount_cents=amount_cents,
                commission_reversal_cents=comm_reversal,
                reason=clean_reason,
                restock_items=actual_restock,
                refunded_by_email=refunded_by_email,
            )
            db.add(refund_model)
            db.flush()
            db.refresh(refund_model)

            new_version_lock_raw = db.scalar(
                update(OrderModel)
                .where(OrderModel.id == order_id)
                .values(
                    refunded_cents=new_refunded,
                    payment_status=new_pst,
                    status=new_ost,
                    version_lock=OrderModel.version_lock + 1,
                    updated_at=func.now(),
                )
                .returning(OrderModel.version_lock)
            )
            assert new_version_lock_raw is not None
            new_version_lock = int(new_version_lock_raw)

            if actual_restock:
                restock_rows = db.execute(
                    select(OrderItemModel.product_id, OrderItemModel.quantity)
                    .where(
                        OrderItemModel.order_id == order_id,
                        OrderItemModel.product_id.is_not(None),
                    )
                    .order_by(OrderItemModel.product_id.asc())
                ).all()
                restock_pairs: list[tuple[UUID, int]] = [
                    (r[0], int(r[1])) for r in restock_rows if r[0] is not None
                ]
                synced_totals: dict[UUID, int] = {}
                if restock_pairs and ctx.has_module(ModuleKey.INVENTORY):
                    synced_totals = inventory_public.restock_branch_items(
                        ctx,
                        branch_id=order_branch_uuid,
                        items=restock_pairs,
                        conn=conn,
                    )
                for pid, restock_qty in restock_pairs:
                    if pid in synced_totals:
                        db.execute(
                            update(ProductModel)
                            .where(ProductModel.id == pid)
                            .values(stock_qty=synced_totals[pid])
                        )
                    else:
                        db.execute(
                            update(ProductModel)
                            .where(ProductModel.id == pid)
                            .values(stock_qty=ProductModel.stock_qty + restock_qty)
                        )

            order_number = str(order.order_number)
            customer_email = str(order.customer_email)
            currency = str(order.currency)

            journal_res: dict[str, Any] | None = None
            if ctx.has_module(ModuleKey.ACCOUNTING):
                journal_res = accounting_public.post_order_refund_journal(
                    ctx=ctx,
                    branch_id=order_branch_uuid,
                    order_id=order_id,
                    order_number=order_number,
                    refund_cents=amount_cents,
                    commission_reversal_cents=comm_reversal,
                    reference_id=refund_id,
                    reference_type="commerce_order_refund",
                    description=f"Order {order_number} refund ({new_pst}): {clean_reason}",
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

            audit_public.record_audit_event(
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
            audit_public.enqueue_outbox_event(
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

            refund_dict = self._serialize_refund(refund_model)

        billing_public.record_commission_accrual(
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
        conn: TransactionHandle | None = None,
    ) -> dict[str, Any]:
        narrowed = narrow_connection(conn)
        cm = nullcontext(narrowed) if narrowed is not None else company_session(ctx)
        with cm as active_conn:
            db = orm_session(active_conn)
            order = db.scalar(select(OrderModel).where(OrderModel.id == order_id).with_for_update())
            if order is None:
                raise NotFoundError("Order not found in company schema")

            total_cents = int(order.total_cents)
            already_refunded = int(order.refunded_cents)
            ledger_amount = total_cents
            comm_cents = billing_public.calculate_commission_cents(total_cents, commission_rate_bps)

            if event_type == PaymentEventType.SUCCEEDED.value:
                ost, pst, lst = OrderStatus.PAID.value, PaymentStatus.PAID.value, "captured"
                db.execute(
                    update(OrderModel)
                    .where(OrderModel.id == order_id)
                    .values(
                        status=ost,
                        payment_status=pst,
                        commission_cents=comm_cents,
                        updated_at=func.now(),
                    )
                )
            elif event_type == PaymentEventType.REFUNDED.value:
                refundable = max(total_cents - already_refunded, 0)
                if refundable <= 0:
                    raise ValidationError("Order is already fully refunded")
                ledger_amount = refundable
                comm_cents = billing_public.calculate_commission_cents(
                    refundable, commission_rate_bps
                )
                ost, pst, lst = (
                    OrderStatus.REFUNDED.value,
                    PaymentStatus.REFUNDED.value,
                    "refunded",
                )
                db.execute(
                    update(OrderModel)
                    .where(OrderModel.id == order_id)
                    .values(
                        status=ost,
                        payment_status=pst,
                        refunded_cents=total_cents,
                        updated_at=func.now(),
                    )
                )
            else:
                ost, pst, lst = (
                    OrderStatus.PENDING_PAYMENT.value,
                    PaymentStatus.FAILED.value,
                    "failed",
                )
                comm_cents = 0
                db.execute(
                    update(OrderModel)
                    .where(OrderModel.id == order_id)
                    .values(
                        status=ost,
                        payment_status=pst,
                        commission_cents=comm_cents,
                        updated_at=func.now(),
                    )
                )

            return {
                "order_id": str(order_id),
                "branch_id": str(order.branch_id),
                "order_number": str(order.order_number),
                "customer_email": str(order.customer_email),
                "customer_name": str(order.customer_name),
                "total_cents": total_cents,
                "ledger_amount": ledger_amount,
                "currency": str(order.currency),
                "order_status": ost,
                "payment_status": pst,
                "ledger_status": lst,
                "commission_cents": comm_cents,
            }

    def aggregate_orders_for_billing(
        self,
        ctx: CompanyContext,
        *,
        period_start: datetime,
        period_end: datetime,
        conn: TransactionHandle | None = None,
    ) -> dict[str, Any]:
        narrowed = narrow_connection(conn)
        cm = nullcontext(narrowed) if narrowed is not None else company_read_only_session(ctx)
        with cm as active_conn:
            if not table_exists(active_conn, ctx.schema_name, "orders"):
                return {
                    "gross_sales_cents": 0,
                    "refunds_cents": 0,
                    "net_sales_cents": 0,
                    "by_branch": [],
                }

            db = orm_session(active_conn)
            refunds_exists = table_exists(active_conn, ctx.schema_name, "order_refunds")

            order_rows = (
                db.execute(
                    select(
                        OrderModel.branch_id,
                        func.coalesce(func.sum(OrderModel.total_cents), 0).label("gross_cents"),
                    )
                    .where(
                        OrderModel.payment_status.in_(
                            (
                                PaymentStatus.PAID.value,
                                PaymentStatus.PARTIALLY_REFUNDED.value,
                                PaymentStatus.REFUNDED.value,
                            )
                        ),
                        OrderModel.created_at >= period_start,
                        OrderModel.created_at < period_end,
                    )
                    .group_by(OrderModel.branch_id)
                )
                .mappings()
                .all()
            )

            refund_by_branch: dict[str, int] = {}
            if refunds_exists:
                ref_rows = (
                    db.execute(
                        select(
                            OrderRefundModel.branch_id,
                            func.coalesce(func.sum(OrderRefundModel.amount_cents), 0).label(
                                "refund_cents"
                            ),
                        )
                        .where(
                            OrderRefundModel.created_at >= period_start,
                            OrderRefundModel.created_at < period_end,
                        )
                        .group_by(OrderRefundModel.branch_id)
                    )
                    .mappings()
                    .all()
                )
                for rr in ref_rows:
                    refund_by_branch[str(rr["branch_id"])] = int(rr["refund_cents"])

                recorded_refunds_subq = (
                    select(func.sum(OrderRefundModel.amount_cents))
                    .where(OrderRefundModel.order_id == OrderModel.id)
                    .correlate(OrderModel)
                    .scalar_subquery()
                )
                webhook_ref_rows = (
                    db.execute(
                        select(
                            OrderModel.branch_id,
                            func.coalesce(
                                func.sum(
                                    func.greatest(
                                        OrderModel.refunded_cents
                                        - func.coalesce(recorded_refunds_subq, 0),
                                        0,
                                    )
                                ),
                                0,
                            ).label("refund_cents"),
                        )
                        .where(
                            OrderModel.refunded_cents > 0,
                            OrderModel.updated_at >= period_start,
                            OrderModel.updated_at < period_end,
                        )
                        .group_by(OrderModel.branch_id)
                    )
                    .mappings()
                    .all()
                )
                for wr in webhook_ref_rows:
                    bkey = str(wr["branch_id"])
                    refund_by_branch[bkey] = refund_by_branch.get(bkey, 0) + int(wr["refund_cents"])
            else:
                direct_ref_rows = (
                    db.execute(
                        select(
                            OrderModel.branch_id,
                            func.coalesce(func.sum(OrderModel.refunded_cents), 0).label(
                                "refund_cents"
                            ),
                        )
                        .where(
                            OrderModel.refunded_cents > 0,
                            OrderModel.updated_at >= period_start,
                            OrderModel.updated_at < period_end,
                        )
                        .group_by(OrderModel.branch_id)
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

    def list_customer_orders_with_items_and_refunds_paginated(
        self,
        ctx: CompanyContext,
        *,
        customer_email: str,
        page: int = 1,
        page_size: int = 50,
        conn: TransactionHandle | None = None,
    ) -> tuple[list[dict[str, Any]], int]:
        offset = (page - 1) * page_size
        email_lower = customer_email.lower()
        narrowed = narrow_connection(conn)
        cm = nullcontext(narrowed) if narrowed is not None else company_read_only_session(ctx)
        with cm as active_conn:
            if not table_exists(active_conn, ctx.schema_name, "orders"):
                return [], 0
            db = orm_session(active_conn)
            total_count = int(
                db.scalar(
                    select(func.count())
                    .select_from(OrderModel)
                    .where(func.lower(OrderModel.customer_email) == email_lower)
                )
                or 0
            )
            order_models = db.scalars(
                select(OrderModel)
                .where(func.lower(OrderModel.customer_email) == email_lower)
                .order_by(OrderModel.created_at.desc(), OrderModel.id.asc())
                .limit(page_size)
                .offset(offset)
            ).all()
            if not order_models:
                return [], total_count

            order_ids = [o.id for o in order_models]
            item_models = (
                db.scalars(
                    select(OrderItemModel)
                    .where(OrderItemModel.order_id.in_(order_ids))
                    .order_by(OrderItemModel.id.asc())
                ).all()
                if table_exists(active_conn, ctx.schema_name, "order_items")
                else []
            )
            refund_models = (
                db.scalars(
                    select(OrderRefundModel)
                    .where(OrderRefundModel.order_id.in_(order_ids))
                    .order_by(OrderRefundModel.created_at.desc())
                ).all()
                if table_exists(active_conn, ctx.schema_name, "order_refunds")
                else []
            )

            items_by_order: dict[str, list[dict[str, Any]]] = {}
            for item in item_models:
                oid_str = str(item.order_id)
                items_by_order.setdefault(oid_str, []).append(
                    {
                        "id": str(item.id),
                        "product_id": str(item.product_id) if item.product_id else None,
                        "product_name": str(item.product_name),
                        "sku": str(item.sku),
                        "quantity": int(item.quantity),
                        "unit_price_cents": int(item.unit_price_cents),
                    }
                )

            refunds_by_order: dict[str, list[dict[str, Any]]] = {}
            for ref in refund_models:
                oid_str = str(ref.order_id)
                refunds_by_order.setdefault(oid_str, []).append(
                    {
                        "amount_cents": int(ref.amount_cents),
                        "reason": str(ref.reason),
                        "created_at": ref.created_at.isoformat(),
                    }
                )

            result: list[dict[str, Any]] = []
            for order in order_models:
                oid_str = str(order.id)
                result.append(
                    {
                        "id": oid_str,
                        "branch_id": str(order.branch_id) if order.branch_id else None,
                        "order_number": str(order.order_number),
                        "status": str(order.status),
                        "payment_status": str(order.payment_status),
                        "total_cents": int(order.total_cents),
                        "refunded_cents": int(order.refunded_cents),
                        "currency": str(order.currency),
                        "created_at": order.created_at.isoformat(),
                        "items": items_by_order.get(oid_str, []),
                        "refunds": refunds_by_order.get(oid_str, []),
                    }
                )
            return result, total_count

    def count_order_summary(
        self,
        ctx: CompanyContext,
        *,
        conn: TransactionHandle | None = None,
    ) -> dict[str, int]:
        narrowed = narrow_connection(conn)
        cm = nullcontext(narrowed) if narrowed is not None else company_read_only_session(ctx)
        with cm as active_conn:
            if not table_exists(active_conn, ctx.schema_name, "orders"):
                return {"orders": 0, "paid_orders": 0, "revenue_cents": 0}
            paid_cond = OrderModel.payment_status.in_(
                (PaymentStatus.PAID.value, PaymentStatus.PARTIALLY_REFUNDED.value)
            )
            row = (
                orm_session(active_conn)
                .execute(
                    select(
                        func.count().label("order_count"),
                        func.count().filter(paid_cond).label("paid_order_count"),
                        func.coalesce(
                            func.sum(
                                func.greatest(
                                    OrderModel.total_cents - OrderModel.refunded_cents,
                                    0,
                                )
                            ).filter(paid_cond),
                            0,
                        ).label("revenue_cents"),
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

    def export_orders_rows(
        self,
        ctx: CompanyContext,
        *,
        conn: TransactionHandle | None = None,
    ) -> list[dict[str, Any]]:
        narrowed = narrow_connection(conn)
        cm = nullcontext(narrowed) if narrowed is not None else company_read_only_session(ctx)
        with cm as active_conn:
            if not table_exists(active_conn, ctx.schema_name, "orders"):
                return []
            rows = (
                orm_session(active_conn)
                .execute(
                    select(
                        OrderModel.order_number,
                        OrderModel.customer_name,
                        OrderModel.customer_email,
                        OrderModel.status,
                        OrderModel.payment_status,
                        OrderModel.total_cents,
                        OrderModel.commission_cents,
                    ).order_by(OrderModel.created_at.desc())
                )
                .mappings()
                .all()
            )
            return [dict(r) for r in rows]
