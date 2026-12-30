from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import text

from app.modules.accounting.infrastructure.repository import SqlAlchemyAccountingRepository
from app.platform.billing.infrastructure.repository import (
    SqlAlchemyBillingRepository,
    calculate_commission_cents,
)
from app.platform.companies.infrastructure.repository import SqlAlchemyCompanyRepository
from app.shared_kernel.domain.constants import (
    ModuleKey,
    OrderStatus,
    PaymentEventType,
    PaymentFlowType,
    PaymentStatus,
)
from app.shared_kernel.domain.exceptions import NotFoundError, ValidationError
from app.shared_kernel.domain.value_objects import CompanyContext
from app.shared_kernel.infrastructure.db.session import company_session, control_session


class SqlAlchemyPaymentWebhookRepository:
    def __init__(
        self,
        billing: SqlAlchemyBillingRepository | None = None,
        accounting: SqlAlchemyAccountingRepository | None = None,
        companies: SqlAlchemyCompanyRepository | None = None,
    ) -> None:
        self._billing = billing or SqlAlchemyBillingRepository()
        self._accounting = accounting or SqlAlchemyAccountingRepository()
        self._companies = companies or SqlAlchemyCompanyRepository()

    def record_idempotency_key(
        self,
        idempotency_key: str,
        company_id: UUID,
        flow_type: str,
        reference_id: UUID,
        event_type: str,
    ) -> bool:
        with control_session() as conn:
            res = conn.execute(
                text(
                    "INSERT INTO public.payment_webhook_events "
                    "(id, idempotency_key, company_id, flow_type, reference_id, "
                    "event_type, status) "
                    "VALUES (:id, :k, :cid, :ft, :rid, :et, 'pending') "
                    "ON CONFLICT (idempotency_key) DO NOTHING"
                ),
                {
                    "id": uuid4(),
                    "k": idempotency_key,
                    "cid": company_id,
                    "ft": flow_type,
                    "rid": reference_id,
                    "et": event_type,
                },
            )
        return bool(res.rowcount and res.rowcount > 0)

    def mark_idempotency_processed(self, idempotency_key: str) -> None:
        with control_session() as conn:
            conn.execute(
                text(
                    "UPDATE public.payment_webhook_events "
                    "SET status = 'processed' WHERE idempotency_key = :k"
                ),
                {"k": idempotency_key},
            )

    def release_idempotency_key(self, idempotency_key: str) -> None:
        with control_session() as conn:
            conn.execute(
                text(
                    "DELETE FROM public.payment_webhook_events "
                    "WHERE idempotency_key = :k AND status = 'pending'"
                ),
                {"k": idempotency_key},
            )

    def settle_order_transaction(
        self,
        ctx: CompanyContext,
        order_id: UUID,
        intent_id: str,
        event_type: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        with company_session(ctx) as conn:
            order = (
                conn.execute(
                    text(
                        "SELECT o.id, o.branch_id, b.name AS branch_name, o.order_number, "
                        "o.customer_email, o.customer_name, o.total_cents, o.refunded_cents, "
                        "o.currency "
                        "FROM orders o JOIN branches b ON b.id = o.branch_id "
                        "WHERE o.id = :oid FOR UPDATE OF o"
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
            comm_cents = calculate_commission_cents(total_cents)

            if event_type == PaymentEventType.SUCCEEDED.value:
                ost, pst, lst = OrderStatus.PAID.value, PaymentStatus.PAID.value, "captured"
                conn.execute(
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
                comm_cents = calculate_commission_cents(refundable)
                ost, pst, lst = (
                    OrderStatus.REFUNDED.value,
                    PaymentStatus.REFUNDED.value,
                    "refunded",
                )
                conn.execute(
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
                conn.execute(
                    text(
                        "UPDATE orders SET status = :ost, payment_status = :pst, "
                        "commission_cents = :comm, updated_at = NOW() WHERE id = :oid"
                    ),
                    {"ost": ost, "pst": pst, "comm": comm_cents, "oid": order_id},
                )

            conn.execute(
                text(
                    "INSERT INTO payment_ledger (id, company_id, branch_id, flow_type, "
                    "reference_id, intent_id, event_type, amount_cents, currency, "
                    "idempotency_key, status) "
                    "VALUES (:id, :cid, :bid, :ft, :rid, :iid, :et, :amt, :cur, :ikey, :st)"
                ),
                {
                    "id": uuid4(),
                    "cid": ctx.company_id,
                    "bid": order["branch_id"],
                    "ft": PaymentFlowType.ORDER.value,
                    "rid": order_id,
                    "iid": intent_id,
                    "et": event_type,
                    "amt": ledger_amount,
                    "cur": str(order["currency"]),
                    "ikey": idempotency_key,
                    "st": lst,
                },
            )

            if event_type == PaymentEventType.SUCCEEDED.value and ctx.has_module(
                ModuleKey.ACCOUNTING
            ):
                sale_lines: list[tuple[str, int, int, str]] = [
                    ("1120", total_cents, 0, f"Gateway settlement {order['order_number']}"),
                    ("4000", 0, total_cents, f"Product sales revenue {order['order_number']}"),
                ]
                if comm_cents > 0:
                    sale_lines.append(("5200", comm_cents, 0, "Platform 1% GMV commission expense"))
                    sale_lines.append(
                        ("2150", 0, comm_cents, "Platform 1% GMV commission payable (due 1st)")
                    )
                self._accounting.post_balanced_journal(
                    ctx=ctx,
                    branch_id=order["branch_id"],
                    reference_type="commerce_order_paid",
                    reference_id=order_id,
                    description=(
                        f"Order {order['order_number']} paid + 1% platform commission accrual"
                    ),
                    lines=sale_lines,
                    conn=conn,
                )
            elif event_type == PaymentEventType.REFUNDED.value and ctx.has_module(
                ModuleKey.ACCOUNTING
            ):
                refund_lines: list[tuple[str, int, int, str]] = [
                    ("4900", ledger_amount, 0, f"Customer refund {order['order_number']}"),
                    ("1120", 0, ledger_amount, f"Cash refund payout {order['order_number']}"),
                ]
                if comm_cents > 0:
                    refund_lines.append(
                        ("2150", comm_cents, 0, "Reversal of 1% commission payable")
                    )
                    refund_lines.append(
                        ("5200", 0, comm_cents, "Reversal of 1% commission expense")
                    )
                self._accounting.post_balanced_journal(
                    ctx=ctx,
                    branch_id=order["branch_id"],
                    reference_type="commerce_order_refunded",
                    reference_id=order_id,
                    description=f"Order {order['order_number']} refunded + 1% commission reversal",
                    lines=refund_lines,
                    conn=conn,
                )

        accrual = None
        if event_type == PaymentEventType.SUCCEEDED.value:
            accrual = self._billing.record_commission_accrual(
                company_id=ctx.company_id,
                branch_id=order["branch_id"],
                branch_name=str(order["branch_name"]),
                order_id=order_id,
                order_number=str(order["order_number"]),
                entry_type="sale",
                gross_amount_cents=total_cents,
            )
        elif event_type == PaymentEventType.REFUNDED.value:
            accrual = self._billing.record_commission_accrual(
                company_id=ctx.company_id,
                branch_id=order["branch_id"],
                branch_name=str(order["branch_name"]),
                order_id=order_id,
                order_number=str(order["order_number"]),
                entry_type="refund_reversal",
                gross_amount_cents=ledger_amount,
            )

        return {
            "order_id": str(order_id),
            "order_number": str(order["order_number"]),
            "branch_name": str(order["branch_name"]),
            "customer_email": str(order["customer_email"]),
            "currency": str(order["currency"]),
            "ledger_amount": ledger_amount,
            "payment_status": pst,
            "platform_commission_1pct_cents": comm_cents,
            "commission_accrual": accrual,
        }

    def settle_commission_invoice_transaction(
        self,
        ctx: CompanyContext,
        invoice_id: UUID,
        intent_id: str,
        event_type: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        inv = self._billing.get_invoice(invoice_id)
        if inv["company_id"] != str(ctx.company_id):
            raise NotFoundError("Commission invoice does not belong to this company")
        if event_type != PaymentEventType.SUCCEEDED.value:
            return {"status": "failed", "invoice_id": str(invoice_id)}

        plan_fee_cents = int(inv.get("plan_fee_cents") or 0)
        modules_fee_cents = int(inv.get("modules_fee_cents") or 0)
        commission_due_cents = int(inv.get("commission_due_cents") or 0)
        raw_total = int(inv.get("total_due_cents") or 0)
        due_cents = (
            raw_total
            if raw_total > 0
            else (plan_fee_cents + modules_fee_cents + commission_due_cents)
        )

        with company_session(ctx) as conn:
            conn.execute(
                text(
                    "INSERT INTO payment_ledger (id, company_id, flow_type, reference_id, "
                    "intent_id, event_type, amount_cents, currency, idempotency_key, status) "
                    "VALUES (:id, :cid, :ft, :rid, :iid, :et, :amt, 'USD', :ikey, 'captured')"
                ),
                {
                    "id": uuid4(),
                    "cid": ctx.company_id,
                    "ft": PaymentFlowType.COMMISSION_INVOICE.value,
                    "rid": invoice_id,
                    "iid": intent_id,
                    "et": event_type,
                    "amt": due_cents,
                    "ikey": idempotency_key,
                },
            )
            if due_cents > 0 and ctx.has_module(ModuleKey.ACCOUNTING):
                journal_lines: list[tuple[str, int, int, str]] = []
                comm_debit = min(commission_due_cents, due_cents)
                sub_debit = due_cents - comm_debit
                if comm_debit > 0:
                    journal_lines.append(
                        ("2150", comm_debit, 0, f"Clear payable {inv['invoice_number']}")
                    )
                if sub_debit > 0:
                    journal_lines.append(
                        (
                            "5100",
                            sub_debit,
                            0,
                            f"Platform subscription & modules fee {inv['invoice_number']}",
                        )
                    )
                journal_lines.append(
                    ("1120", 0, due_cents, f"Paid platform invoice {inv['invoice_number']}")
                )
                self._accounting.post_balanced_journal(
                    ctx=ctx,
                    branch_id=None,
                    reference_type="platform_commission_paid",
                    reference_id=invoice_id,
                    description=f"Settled Platform Billing Invoice {inv['invoice_number']}",
                    lines=journal_lines,
                    conn=conn,
                )

        paid_inv = self._billing.mark_invoice_paid(invoice_id, idempotency_key)
        return {
            "status": "processed",
            "invoice": paid_inv,
            "due_cents": due_cents,
        }

    def settle_subscription_transaction(
        self,
        ctx: CompanyContext,
        reference_id: UUID,
        plan_code: str,
        intent_id: str,
        event_type: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        if event_type != PaymentEventType.SUCCEEDED.value:
            return {"status": "failed", "plan_code": plan_code}

        plan = self._companies.switch_subscription_plan(ctx.company_id, plan_code)
        amount = int(plan["monthly_price_cents"])

        with company_session(ctx) as conn:
            conn.execute(
                text(
                    "INSERT INTO payment_ledger (id, company_id, flow_type, reference_id, "
                    "intent_id, event_type, amount_cents, currency, idempotency_key, status) "
                    "VALUES (:id, :cid, :ft, :rid, :iid, :et, :amt, 'USD', :ikey, 'captured')"
                ),
                {
                    "id": uuid4(),
                    "cid": ctx.company_id,
                    "ft": PaymentFlowType.SUBSCRIPTION.value,
                    "rid": reference_id,
                    "iid": intent_id,
                    "et": event_type,
                    "amt": amount,
                    "ikey": idempotency_key,
                },
            )
            if amount > 0 and ctx.has_module(ModuleKey.ACCOUNTING):
                self._accounting.post_balanced_journal(
                    ctx=ctx,
                    branch_id=None,
                    reference_type="platform_subscription",
                    reference_id=reference_id,
                    description=f"Platform subscription plan '{plan['name']}'",
                    lines=[
                        ("5100", amount, 0, f"SaaS Subscription ({plan['name']})"),
                        ("1120", 0, amount, f"Paid platform subscription ({plan['name']})"),
                    ],
                    conn=conn,
                )

        return {
            "status": "processed",
            "plan": plan,
            "amount": amount,
        }

    def settle_lookup_transaction(
        self,
        ctx: CompanyContext,
        lookup_order_id: UUID,
        intent_id: str,
        event_type: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        with company_session(ctx) as conn:
            row = (
                conn.execute(
                    text(
                        "SELECT id, record_code, requester_email, fee_cents "
                        "FROM lookup_orders WHERE id = :id FOR UPDATE"
                    ),
                    {"id": lookup_order_id},
                )
                .mappings()
                .first()
            )
            if not row:
                raise NotFoundError("Lookup order not found")

            fee = int(row["fee_cents"])
            new_st = (
                PaymentStatus.PAID.value
                if event_type == PaymentEventType.SUCCEEDED.value
                else PaymentStatus.FAILED.value
            )
            if new_st == PaymentStatus.PAID.value:
                conn.execute(
                    text(
                        "UPDATE lookup_orders SET payment_status = :st, unlocked_at = NOW() "
                        "WHERE id = :id"
                    ),
                    {"st": new_st, "id": lookup_order_id},
                )
            else:
                conn.execute(
                    text("UPDATE lookup_orders SET payment_status = :st WHERE id = :id"),
                    {"st": new_st, "id": lookup_order_id},
                )
            conn.execute(
                text(
                    "INSERT INTO payment_ledger (id, company_id, flow_type, reference_id, "
                    "intent_id, event_type, amount_cents, currency, idempotency_key, status) "
                    "VALUES (:id, :cid, :ft, :rid, :iid, :et, :amt, 'USD', :ikey, :st)"
                ),
                {
                    "id": uuid4(),
                    "cid": ctx.company_id,
                    "ft": PaymentFlowType.LOOKUP.value,
                    "rid": lookup_order_id,
                    "iid": intent_id,
                    "et": event_type,
                    "amt": fee,
                    "ikey": idempotency_key,
                    "st": "captured" if new_st == PaymentStatus.PAID.value else "failed",
                },
            )
            record = (
                conn.execute(
                    text(
                        "SELECT record_code, category, subject_name, status_badge, summary, "
                        "details_json FROM lookup_records WHERE record_code = :code"
                    ),
                    {"code": row["record_code"]},
                )
                .mappings()
                .first()
            )
            if (
                new_st == PaymentStatus.PAID.value
                and fee > 0
                and ctx.has_module(ModuleKey.ACCOUNTING)
            ):
                self._accounting.post_balanced_journal(
                    ctx=ctx,
                    branch_id=None,
                    reference_type="paid_lookup",
                    reference_id=lookup_order_id,
                    description=f"Paid lookup verification for {row['record_code']}",
                    lines=[
                        ("1120", fee, 0, f"Lookup fee {row['record_code']}"),
                        ("4100", 0, fee, f"Paid lookup revenue {row['record_code']}"),
                    ],
                    conn=conn,
                )

        return {
            "status": "processed",
            "flow_type": PaymentFlowType.LOOKUP.value,
            "lookup_order_id": str(lookup_order_id),
            "payment_status": new_st,
            "unlocked_record": dict(record) if (record and new_st == "paid") else None,
        }
