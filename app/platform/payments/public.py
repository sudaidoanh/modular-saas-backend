from __future__ import annotations

from typing import Any
from uuid import UUID

from app.platform.payments.domain.ports import PaymentWebhookRepositoryPort
from app.shared_kernel.domain.ports import MailPort, PaymentGatewayPort, TransactionHandle
from app.shared_kernel.domain.value_objects import CompanyContext


def _payment_repo() -> PaymentWebhookRepositoryPort:
    from app.platform.payments.wiring import get_payment_webhook_repository_port

    return get_payment_webhook_repository_port()


def record_payment_ledger_entry(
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
    conn: TransactionHandle | None = None,
) -> dict[str, Any]:
    return _payment_repo().record_payment_ledger_entry(
        ctx,
        flow_type=flow_type,
        reference_id=reference_id,
        intent_id=intent_id,
        event_type=event_type,
        amount_cents=amount_cents,
        idempotency_key=idempotency_key,
        status=status,
        branch_id=branch_id,
        currency=currency,
        provider=provider,
        conn=conn,
    )


def process_unified_webhook(
    ctx: CompanyContext,
    raw_body: bytes,
    signature: str,
    gateway: PaymentGatewayPort,
    mail: MailPort,
) -> dict[str, Any]:
    from app.platform.payments.wiring import build_payment_webhook_use_case

    return build_payment_webhook_use_case(gateway=gateway, mail=mail).execute(
        ctx, raw_body, signature
    )


def list_ledger_by_request_id(
    ctx: CompanyContext,
    request_id: str,
    *,
    conn: TransactionHandle | None = None,
) -> list[dict[str, Any]]:
    return _payment_repo().list_ledger_by_request_id(ctx, request_id, conn=conn)
