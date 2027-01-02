from __future__ import annotations

from contextlib import nullcontext
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Connection, delete, insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.modules.accounting.public import (
    post_commission_invoice_payment_journal,
    post_lookup_fee_journal,
    post_order_payment_journal,
    post_order_refund_journal,
    post_subscription_payment_journal,
)
from app.modules.commerce.public import settle_order_from_webhook
from app.modules.lookup.public import unlock_lookup_order_from_webhook
from app.organization.branches.public import get_branch_by_id
from app.platform.billing.public import (
    get_invoice_by_id,
    mark_invoice_paid,
    record_commission_accrual,
)
from app.platform.companies.public import update_subscription
from app.platform.payments.infrastructure.models import (
    PaymentLedgerModel,
    PaymentWebhookEventModel,
)
from app.shared_kernel.domain.constants import (
    ModuleKey,
    PaymentEventType,
    PaymentFlowType,
    PaymentStatus,
)
from app.shared_kernel.domain.exceptions import NotFoundError
from app.shared_kernel.domain.ports import TransactionHandle
from app.shared_kernel.domain.value_objects import CompanyContext
from app.shared_kernel.infrastructure.db.orm import orm_session
from app.shared_kernel.infrastructure.db.pg_introspection import table_exists
from app.shared_kernel.infrastructure.db.session import (
    company_read_only_session,
    company_session,
    control_session,
    narrow_connection,
)
from app.shared_kernel.infrastructure.observability.request_context import get_request_id


def _serialize_ledger(model: PaymentLedgerModel) -> dict[str, Any]:
    return {
        "id": str(model.id),
        "company_id": str(model.company_id),
        "branch_id": str(model.branch_id) if model.branch_id else None,
        "flow_type": str(model.flow_type),
        "reference_id": str(model.reference_id),
        "intent_id": str(model.intent_id),
        "provider": str(model.provider),
        "event_type": str(model.event_type),
        "amount_cents": int(model.amount_cents),
        "currency": str(model.currency),
        "idempotency_key": str(model.idempotency_key),
        "status": str(model.status),
        "request_id": model.request_id,
        "created_at": model.created_at.isoformat(),
    }


class SqlAlchemyPaymentWebhookRepository:
    def record_idempotency_key(
        self,
        idempotency_key: str,
        company_id: UUID,
        flow_type: str,
        reference_id: UUID,
        event_type: str,
    ) -> bool:
        with control_session() as conn:
            inserted_id = orm_session(conn).scalar(
                pg_insert(PaymentWebhookEventModel)
                .values(
                    id=uuid4(),
                    idempotency_key=idempotency_key,
                    company_id=company_id,
                    flow_type=flow_type,
                    reference_id=reference_id,
                    event_type=event_type,
                    status="pending",
                    request_id=get_request_id(),
                )
                .on_conflict_do_nothing(
                    index_elements=[PaymentWebhookEventModel.idempotency_key],
                )
                .returning(PaymentWebhookEventModel.id)
            )
        return inserted_id is not None

    def mark_idempotency_processed(self, idempotency_key: str) -> None:
        with control_session() as conn:
            orm_session(conn).execute(
                update(PaymentWebhookEventModel)
                .where(PaymentWebhookEventModel.idempotency_key == idempotency_key)
                .values(status="processed")
            )

    def release_idempotency_key(self, idempotency_key: str) -> None:
        with control_session() as conn:
            orm_session(conn).execute(
                delete(PaymentWebhookEventModel).where(
                    PaymentWebhookEventModel.idempotency_key == idempotency_key,
                    PaymentWebhookEventModel.status == "pending",
                )
            )

    def record_payment_ledger_entry(
        self,
        ctx: CompanyContext,
        *,
        flow_type: str,
        reference_id: UUID,
        intent_id: str,
        event_type: str,
        amount_cents: int,
        idempotency_key: str,
        status: str,
        branch_id: UUID | None = None,
        currency: str = "USD",
        provider: str = "sandbox_hmac",
        request_id: str | None = None,
        conn: TransactionHandle | None = None,
    ) -> dict[str, Any]:
        sa_conn = narrow_connection(conn)
        entry_id = uuid4()
        effective_req_id = request_id if request_id is not None else get_request_id()

        def _insert(active_conn: Connection) -> dict[str, Any]:
            orm_session(active_conn).execute(
                insert(PaymentLedgerModel).values(
                    id=entry_id,
                    company_id=ctx.company_id,
                    branch_id=branch_id,
                    flow_type=flow_type,
                    reference_id=reference_id,
                    intent_id=intent_id,
                    provider=provider,
                    event_type=event_type,
                    amount_cents=amount_cents,
                    currency=currency,
                    idempotency_key=idempotency_key,
                    status=status,
                    request_id=effective_req_id,
                )
            )
            return {
                "id": str(entry_id),
                "company_id": str(ctx.company_id),
                "branch_id": str(branch_id) if branch_id else None,
                "flow_type": flow_type,
                "reference_id": str(reference_id),
                "intent_id": intent_id,
                "event_type": event_type,
                "amount_cents": amount_cents,
                "currency": currency,
                "idempotency_key": idempotency_key,
                "status": status,
                "request_id": effective_req_id,
            }

        if sa_conn is not None:
            return _insert(sa_conn)
        with company_session(ctx) as session_conn:
            return _insert(session_conn)

    def list_ledger_by_request_id(
        self,
        ctx: CompanyContext,
        request_id: str,
        *,
        limit: int = 200,
        conn: TransactionHandle | None = None,
    ) -> list[dict[str, Any]]:
        sa_conn = narrow_connection(conn)
        clean_req = request_id.strip()
        if not clean_req:
            return []
        safe_limit = max(1, min(int(limit), 500))
        cm = nullcontext(sa_conn) if sa_conn is not None else company_read_only_session(ctx)
        with cm as active_conn:
            if not table_exists(active_conn, ctx.schema_name, "payment_ledger"):
                return []
            models = (
                orm_session(active_conn)
                .scalars(
                    select(PaymentLedgerModel)
                    .where(PaymentLedgerModel.request_id == clean_req)
                    .order_by(PaymentLedgerModel.created_at.asc(), PaymentLedgerModel.id.asc())
                    .limit(safe_limit)
                )
                .all()
            )
            return [_serialize_ledger(m) for m in models]

    def settle_order_transaction(
        self,
        ctx: CompanyContext,
        order_id: UUID,
        intent_id: str,
        event_type: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        with company_session(ctx) as conn:
            order = settle_order_from_webhook(
                ctx,
                order_id,
                event_type=event_type,
                conn=conn,
            )
            branch_uuid = UUID(str(order["branch_id"]))
            branch = get_branch_by_id(ctx, branch_uuid, conn=conn)
            branch_name = str(branch["name"]) if branch is not None else "Branch"

            total_cents = int(order["total_cents"])
            ledger_amount = int(order["ledger_amount"])
            comm_cents = int(order["commission_cents"])
            pst = str(order["payment_status"])
            lst = str(order["ledger_status"])

            self.record_payment_ledger_entry(
                ctx,
                branch_id=branch_uuid,
                flow_type=PaymentFlowType.ORDER.value,
                reference_id=order_id,
                intent_id=intent_id,
                event_type=event_type,
                amount_cents=ledger_amount,
                currency=str(order["currency"]),
                idempotency_key=idempotency_key,
                status=lst,
                conn=conn,
            )

            if event_type == PaymentEventType.SUCCEEDED.value and ctx.has_module(
                ModuleKey.ACCOUNTING
            ):
                post_order_payment_journal(
                    ctx,
                    branch_id=branch_uuid,
                    order_id=order_id,
                    order_number=str(order["order_number"]),
                    total_cents=total_cents,
                    commission_cents=comm_cents,
                    conn=conn,
                )
            elif event_type == PaymentEventType.REFUNDED.value and ctx.has_module(
                ModuleKey.ACCOUNTING
            ):
                post_order_refund_journal(
                    ctx,
                    branch_id=branch_uuid,
                    order_id=order_id,
                    order_number=str(order["order_number"]),
                    refund_cents=ledger_amount,
                    commission_reversal_cents=comm_cents,
                    conn=conn,
                )

        accrual = None
        if event_type == PaymentEventType.SUCCEEDED.value:
            accrual = record_commission_accrual(
                company_id=ctx.company_id,
                branch_id=branch_uuid,
                branch_name=branch_name,
                order_id=order_id,
                order_number=str(order["order_number"]),
                entry_type="sale",
                gross_amount_cents=total_cents,
            )
        elif event_type == PaymentEventType.REFUNDED.value:
            accrual = record_commission_accrual(
                company_id=ctx.company_id,
                branch_id=branch_uuid,
                branch_name=branch_name,
                order_id=order_id,
                order_number=str(order["order_number"]),
                entry_type="refund_reversal",
                gross_amount_cents=ledger_amount,
            )

        return {
            "order_id": str(order_id),
            "order_number": str(order["order_number"]),
            "branch_name": branch_name,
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
        inv = get_invoice_by_id(invoice_id)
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
            self.record_payment_ledger_entry(
                ctx,
                branch_id=None,
                flow_type=PaymentFlowType.COMMISSION_INVOICE.value,
                reference_id=invoice_id,
                intent_id=intent_id,
                event_type=event_type,
                amount_cents=due_cents,
                currency="USD",
                idempotency_key=idempotency_key,
                status="captured",
                conn=conn,
            )
            if due_cents > 0 and ctx.has_module(ModuleKey.ACCOUNTING):
                post_commission_invoice_payment_journal(
                    ctx,
                    invoice_id=invoice_id,
                    invoice_number=str(inv["invoice_number"]),
                    due_cents=due_cents,
                    commission_due_cents=commission_due_cents,
                    conn=conn,
                )

        paid_inv = mark_invoice_paid(invoice_id, idempotency_key)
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

        plan = update_subscription(ctx.company_id, plan_code)
        amount = int(plan["monthly_price_cents"])

        with company_session(ctx) as conn:
            self.record_payment_ledger_entry(
                ctx,
                branch_id=None,
                flow_type=PaymentFlowType.SUBSCRIPTION.value,
                reference_id=reference_id,
                intent_id=intent_id,
                event_type=event_type,
                amount_cents=amount,
                currency="USD",
                idempotency_key=idempotency_key,
                status="captured",
                conn=conn,
            )
            if amount > 0 and ctx.has_module(ModuleKey.ACCOUNTING):
                post_subscription_payment_journal(
                    ctx,
                    reference_id=reference_id,
                    plan_name=str(plan["name"]),
                    amount_cents=amount,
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
            lookup_res = unlock_lookup_order_from_webhook(
                ctx,
                lookup_order_id,
                event_type=event_type,
                conn=conn,
            )
            fee = int(lookup_res["fee_cents"])
            new_st = str(lookup_res["payment_status"])
            self.record_payment_ledger_entry(
                ctx,
                branch_id=None,
                flow_type=PaymentFlowType.LOOKUP.value,
                reference_id=lookup_order_id,
                intent_id=intent_id,
                event_type=event_type,
                amount_cents=fee,
                currency="USD",
                idempotency_key=idempotency_key,
                status="captured" if new_st == PaymentStatus.PAID.value else "failed",
                conn=conn,
            )
            if (
                new_st == PaymentStatus.PAID.value
                and fee > 0
                and ctx.has_module(ModuleKey.ACCOUNTING)
            ):
                post_lookup_fee_journal(
                    ctx,
                    lookup_order_id=lookup_order_id,
                    record_code=str(lookup_res["record_code"]),
                    fee_cents=fee,
                    conn=conn,
                )

        return {
            "status": "processed",
            "flow_type": PaymentFlowType.LOOKUP.value,
            "lookup_order_id": str(lookup_order_id),
            "payment_status": new_st,
            "unlocked_record": lookup_res["unlocked_record"],
        }
