from __future__ import annotations

import json
import logging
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
    OrderStatus,
    PaymentEventType,
    PaymentFlowType,
    PaymentStatus,
)
from app.shared_kernel.domain.exceptions import (
    InvalidWebhookSignatureError,
    NotFoundError,
    ValidationError,
)
from app.shared_kernel.domain.ports import MailPort, PaymentGatewayPort
from app.shared_kernel.domain.value_objects import CompanyContext
from app.shared_kernel.infrastructure.db.session import company_session, control_session

logger = logging.getLogger(__name__)


class UnifiedPaymentWebhookUseCase:
    """Handles all 4 real-world SaaS payment flows with HMAC-SHA256 + Idempotency + Accounting:
    1. `order`              — End-User Commerce purchase & refunds (+1% / -1% platform accrual)
    2. `commission_invoice` — Company Owner paying 1st-of-month 1% Platform Commission invoice
    3. `subscription`       — Company Owner paying Platform for a Subscription Plan/Module upgrade
    4. `lookup`             — End-User paying per-query fee to unlock verified Lookup record
    """

    def __init__(self, gateway: PaymentGatewayPort, mail: MailPort) -> None:
        self._gateway = gateway
        self._mail = mail
        self._billing = SqlAlchemyBillingRepository()
        self._accounting = SqlAlchemyAccountingRepository()
        self._companies = SqlAlchemyCompanyRepository()

    def execute(self, ctx: CompanyContext, raw_body: bytes, signature: str) -> dict[str, Any]:
        if not self._gateway.verify_webhook_signature(raw_body, signature):
            raise InvalidWebhookSignatureError("Invalid HMAC-SHA256 webhook signature")

        payload = json.loads(raw_body.decode("utf-8"))
        idempotency_key = str(payload.get("idempotency_key", "")).strip()
        flow_type = str(payload.get("flow_type", PaymentFlowType.ORDER.value))
        reference_id = UUID(str(payload["reference_id"]))
        intent_id = str(payload.get("intent_id", f"pi_{reference_id}"))
        event_type = str(payload["event_type"])

        if not idempotency_key:
            raise ValidationError("idempotency_key is required")

        with control_session() as conn:
            dup = (
                conn.execute(
                    text("SELECT id FROM public.payment_webhook_events WHERE idempotency_key = :k"),
                    {"k": idempotency_key},
                )
                .mappings()
                .first()
            )
            if dup:
                return {
                    "status": "duplicate_ignored",
                    "flow_type": flow_type,
                    "idempotency_key": idempotency_key,
                    "reference_id": str(reference_id),
                }
            conn.execute(
                text(
                    "INSERT INTO public.payment_webhook_events "
                    "(id, idempotency_key, company_id, flow_type, reference_id, "
                    "event_type, status) "
                    "VALUES (:id, :k, :cid, :ft, :rid, :et, 'processed')"
                ),
                {
                    "id": uuid4(),
                    "k": idempotency_key,
                    "cid": ctx.company_id,
                    "ft": flow_type,
                    "rid": reference_id,
                    "et": event_type,
                },
            )

        if flow_type == PaymentFlowType.ORDER.value:
            return self._settle_order(ctx, reference_id, intent_id, event_type, idempotency_key)
        if flow_type == PaymentFlowType.COMMISSION_INVOICE.value:
            return self._settle_commission_invoice(
                ctx, reference_id, intent_id, event_type, idempotency_key
            )
        if flow_type == PaymentFlowType.SUBSCRIPTION.value:
            plan_code = str(payload.get("plan_code", ctx.plan_code))
            return self._settle_subscription(
                ctx, reference_id, plan_code, intent_id, event_type, idempotency_key
            )
        if flow_type == PaymentFlowType.LOOKUP.value:
            return self._settle_lookup(ctx, reference_id, intent_id, event_type, idempotency_key)

        raise ValidationError(f"Unsupported payment flow_type '{flow_type}'")

    def _safe_send_email(self, to_email: str, subject: str, body_text: str) -> dict[str, Any]:
        try:
            return self._mail.send_email(
                to_email=to_email,
                subject=subject,
                body_text=body_text,
            )
        except Exception as exc:
            logger.warning(
                "Failed to send payment notification email to %s",
                to_email,
                exc_info=True,
            )
            return {"delivered": False, "to": to_email, "subject": subject, "error": str(exc)}

    def _settle_order(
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

            if event_type == PaymentEventType.SUCCEEDED.value:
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
            elif event_type == PaymentEventType.REFUNDED.value:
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

        mail_res = None
        if event_type in (PaymentEventType.SUCCEEDED.value, PaymentEventType.REFUNDED.value):
            mail_res = self._safe_send_email(
                to_email=str(order["customer_email"]),
                subject=f"[{ctx.name}] Order {order['order_number']} — {pst.upper()}",
                body_text=(
                    f"Order {order['order_number']} ({order['branch_name']}) status: {pst}.\n"
                    f"Amount: ${ledger_amount / 100:.2f} {order['currency']}\n"
                ),
            )

        return {
            "status": "processed",
            "flow_type": PaymentFlowType.ORDER.value,
            "order_id": str(order_id),
            "order_number": str(order["order_number"]),
            "payment_status": pst,
            "platform_commission_1pct_cents": comm_cents,
            "commission_accrual": accrual,
            "mail": mail_res,
        }

    def _settle_commission_invoice(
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

        due_cents = int(inv["commission_due_cents"])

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
            if due_cents > 0:
                self._accounting.post_balanced_journal(
                    ctx=ctx,
                    branch_id=None,
                    reference_type="platform_commission_paid",
                    reference_id=invoice_id,
                    description=f"Settled 1% Platform Commission Invoice {inv['invoice_number']}",
                    lines=[
                        ("2150", due_cents, 0, f"Clear payable {inv['invoice_number']}"),
                        ("1120", 0, due_cents, f"Paid platform invoice {inv['invoice_number']}"),
                    ],
                    conn=conn,
                )

        paid_inv = self._billing.mark_invoice_paid(invoice_id, idempotency_key)

        mail_res = self._safe_send_email(
            to_email=ctx.owner_email,
            subject=f"[Platform Billing] Paid {paid_inv['invoice_number']} (1% GMV)",
            body_text=(
                f"Company {ctx.name} has settled {paid_inv['invoice_number']} "
                f"for {paid_inv['billing_month']}.\n"
                f"Net Sales: ${paid_inv['net_sales_cents'] / 100:.2f}\n"
                f"1% Commission Paid: ${due_cents / 100:.2f}\n"
            ),
        )
        return {
            "status": "processed",
            "flow_type": PaymentFlowType.COMMISSION_INVOICE.value,
            "invoice": paid_inv,
            "mail": mail_res,
        }

    def _settle_subscription(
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
            if amount > 0:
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
        mail_res = self._safe_send_email(
            to_email=ctx.owner_email,
            subject=f"[Platform Subscription] {ctx.name} upgraded to {plan['name']}",
            body_text=(
                f"Your company subscription is now active on {plan['name']} "
                f"(${amount / 100:.2f}/mo, max {plan['max_branches']} branches).\n"
                f"Enabled modules: {', '.join(plan['included_modules'])}\n"
            ),
        )
        return {
            "status": "processed",
            "flow_type": PaymentFlowType.SUBSCRIPTION.value,
            "plan": plan,
            "mail": mail_res,
        }

    def _settle_lookup(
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
                        "FROM lookup_orders WHERE id = :id"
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
            if new_st == PaymentStatus.PAID.value and fee > 0:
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
