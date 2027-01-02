from __future__ import annotations

import json
import logging
from typing import Any
from uuid import UUID

from app.platform.payments.domain.ports import PaymentWebhookRepositoryPort
from app.shared_kernel.domain.constants import PaymentEventType, PaymentFlowType
from app.shared_kernel.domain.exceptions import InvalidWebhookSignatureError, ValidationError
from app.shared_kernel.domain.ports import (
    MailPort,
    NotificationHubPort,
    PaymentGatewayPort,
    RequestContextPort,
)
from app.shared_kernel.domain.value_objects import CompanyContext

logger = logging.getLogger(__name__)


class UnifiedPaymentWebhookUseCase:
    """Handles all 4 real-world SaaS payment flows with HMAC-SHA256 + Idempotency + Accounting:
    1. `order`              — End-User Commerce purchase & refunds (+1% / -1% platform accrual)
    2. `commission_invoice` — Company Owner paying 1st-of-month 1% Platform Commission invoice
    3. `subscription`       — Company Owner paying Platform for a Subscription Plan/Module upgrade
    4. `lookup`             — End-User paying per-query fee to unlock verified Lookup record
    """

    def __init__(
        self,
        gateway: PaymentGatewayPort,
        mail: MailPort,
        repo: PaymentWebhookRepositoryPort,
        request_ctx: RequestContextPort,
        notification_hub: NotificationHubPort,
    ) -> None:
        self._gateway = gateway
        self._mail = mail
        self._repo = repo
        self._request_ctx = request_ctx
        self._notification_hub = notification_hub

    def execute(self, ctx: CompanyContext, raw_body: bytes, signature: str) -> dict[str, Any]:
        if not self._gateway.verify_webhook_signature(raw_body, signature):
            raise InvalidWebhookSignatureError("Invalid HMAC-SHA256 webhook signature")

        try:
            payload = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValidationError("Invalid JSON webhook payload") from exc

        if not isinstance(payload, dict):
            raise ValidationError("Webhook payload must be a JSON object")

        raw_idem = payload.get("idempotency_key")
        idempotency_key = raw_idem.strip() if isinstance(raw_idem, str) else ""
        if not idempotency_key:
            raise ValidationError("idempotency_key is required")
        if len(idempotency_key) > 128:
            raise ValidationError("idempotency_key exceeds maximum length of 128 characters")

        raw_flow = payload.get("flow_type", PaymentFlowType.ORDER.value)
        flow_type = raw_flow.strip() if isinstance(raw_flow, str) else ""
        supported_flows = {ft.value for ft in PaymentFlowType}
        if flow_type not in supported_flows:
            raise ValidationError(f"Unsupported payment flow_type '{flow_type}'")

        raw_ref = payload.get("reference_id")
        if raw_ref is None or str(raw_ref).strip() == "":
            raise ValidationError("reference_id is required")
        try:
            reference_id = UUID(str(raw_ref).strip())
        except ValueError as exc:
            raise ValidationError(f"Invalid reference_id '{raw_ref}'") from exc

        raw_event = payload.get("event_type")
        event_type = raw_event.strip() if isinstance(raw_event, str) else ""
        if not event_type:
            raise ValidationError("event_type is required")

        raw_intent = payload.get("intent_id")
        intent_id = (
            raw_intent.strip()
            if isinstance(raw_intent, str) and raw_intent.strip()
            else f"pi_{reference_id}"
        )

        recorded = self._repo.record_idempotency_key(
            idempotency_key=idempotency_key,
            company_id=ctx.company_id,
            flow_type=flow_type,
            reference_id=reference_id,
            event_type=event_type,
        )
        if not recorded:
            dup_result: dict[str, Any] = {
                "status": "duplicate_ignored",
                "flow_type": flow_type,
                "idempotency_key": idempotency_key,
                "reference_id": str(reference_id),
            }
            req_id = self._request_ctx.get_request_id()
            if req_id is not None:
                dup_result["request_id"] = req_id
            return dup_result

        try:
            if flow_type == PaymentFlowType.ORDER.value:
                result = self._settle_order(
                    ctx, reference_id, intent_id, event_type, idempotency_key
                )
            elif flow_type == PaymentFlowType.COMMISSION_INVOICE.value:
                result = self._settle_commission_invoice(
                    ctx, reference_id, intent_id, event_type, idempotency_key
                )
            elif flow_type == PaymentFlowType.SUBSCRIPTION.value:
                plan_code = str(payload.get("plan_code", ctx.plan_code))
                result = self._settle_subscription(
                    ctx, reference_id, plan_code, intent_id, event_type, idempotency_key
                )
            elif flow_type == PaymentFlowType.LOOKUP.value:
                result = self._repo.settle_lookup_transaction(
                    ctx, reference_id, intent_id, event_type, idempotency_key
                )
            else:
                raise ValidationError(f"Unsupported payment flow_type '{flow_type}'")
        except Exception:
            self._repo.release_idempotency_key(idempotency_key)
            raise

        self._repo.mark_idempotency_processed(idempotency_key)
        req_id = self._request_ctx.get_request_id()
        if req_id is not None:
            result.setdefault("request_id", req_id)
        return result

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
        settled = self._repo.settle_order_transaction(
            ctx=ctx,
            order_id=order_id,
            intent_id=intent_id,
            event_type=event_type,
            idempotency_key=idempotency_key,
        )

        mail_res = None
        if event_type in (PaymentEventType.SUCCEEDED.value, PaymentEventType.REFUNDED.value):
            pst = str(settled["payment_status"])
            ledger_amount = int(settled["ledger_amount"])
            mail_res = self._safe_send_email(
                to_email=str(settled["customer_email"]),
                subject=f"[{ctx.name}] Order {settled['order_number']} — {pst.upper()}",
                body_text=(
                    f"Order {settled['order_number']} ({settled['branch_name']}) status: {pst}.\n"
                    f"Amount: ${ledger_amount / 100:.2f} {settled['currency']}\n"
                ),
            )
            if event_type == PaymentEventType.SUCCEEDED.value:
                self._notification_hub.publish_tenant(
                    ctx.slug,
                    "order.paid",
                    "Order Payment Settled",
                    (
                        f"Order {settled['order_number']} settled for "
                        f"${ledger_amount / 100:.2f} {settled['currency']}."
                    ),
                    severity="success",
                    metadata={
                        "order_id": str(settled["order_id"]),
                        "order_number": str(settled["order_number"]),
                        "payment_status": pst,
                        "amount_cents": ledger_amount,
                    },
                )
            elif event_type == PaymentEventType.REFUNDED.value:
                self._notification_hub.publish_tenant(
                    ctx.slug,
                    "order.refunded",
                    "Order Refund Settled",
                    (
                        f"Order {settled['order_number']} refunded "
                        f"(${ledger_amount / 100:.2f} {settled['currency']})."
                    ),
                    severity="warning",
                    metadata={
                        "order_id": str(settled["order_id"]),
                        "order_number": str(settled["order_number"]),
                        "payment_status": pst,
                        "amount_cents": ledger_amount,
                    },
                )

        return {
            "status": "processed",
            "flow_type": PaymentFlowType.ORDER.value,
            "order_id": settled["order_id"],
            "order_number": settled["order_number"],
            "payment_status": settled["payment_status"],
            "platform_commission_1pct_cents": settled["platform_commission_1pct_cents"],
            "commission_accrual": settled["commission_accrual"],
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
        settled = self._repo.settle_commission_invoice_transaction(
            ctx=ctx,
            invoice_id=invoice_id,
            intent_id=intent_id,
            event_type=event_type,
            idempotency_key=idempotency_key,
        )
        if settled["status"] != "processed":
            return {"status": "failed", "invoice_id": str(invoice_id)}

        paid_inv = settled["invoice"]
        due_cents = int(settled["due_cents"])
        mail_res = self._safe_send_email(
            to_email=ctx.owner_email,
            subject=f"[Platform Billing] Paid {paid_inv['invoice_number']}",
            body_text=(
                f"Company {ctx.name} has settled {paid_inv['invoice_number']} "
                f"for {paid_inv['billing_month']}.\n"
                f"Plan Fee: ${int(paid_inv.get('plan_fee_cents') or 0) / 100:.2f}\n"
                f"Modules Fee: ${int(paid_inv.get('modules_fee_cents') or 0) / 100:.2f}\n"
                f"Net Sales: ${paid_inv['net_sales_cents'] / 100:.2f}\n"
                f"1% Commission: ${paid_inv['commission_due_cents'] / 100:.2f}\n"
                f"Total Paid: ${due_cents / 100:.2f}\n"
            ),
        )
        return {
            "status": "processed",
            "flow_type": PaymentFlowType.COMMISSION_INVOICE.value,
            "invoice": paid_inv,
            "due_cents": due_cents,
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
        settled = self._repo.settle_subscription_transaction(
            ctx=ctx,
            reference_id=reference_id,
            plan_code=plan_code,
            intent_id=intent_id,
            event_type=event_type,
            idempotency_key=idempotency_key,
        )
        if settled["status"] != "processed":
            return {"status": "failed", "plan_code": plan_code}

        plan = settled["plan"]
        amount = int(settled["amount"])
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
