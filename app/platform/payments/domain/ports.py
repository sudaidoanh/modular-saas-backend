from __future__ import annotations

from typing import Any, Protocol
from uuid import UUID

from app.shared_kernel.domain.ports import TransactionHandle
from app.shared_kernel.domain.value_objects import CompanyContext


class PaymentWebhookRepositoryPort(Protocol):
    def record_idempotency_key(
        self,
        idempotency_key: str,
        company_id: UUID,
        flow_type: str,
        reference_id: UUID,
        event_type: str,
    ) -> bool: ...

    def mark_idempotency_processed(self, idempotency_key: str) -> None: ...

    def release_idempotency_key(self, idempotency_key: str) -> None: ...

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
    ) -> dict[str, Any]: ...

    def list_ledger_by_request_id(
        self,
        ctx: CompanyContext,
        request_id: str,
        *,
        limit: int = 200,
        conn: TransactionHandle | None = None,
    ) -> list[dict[str, Any]]: ...

    def settle_order_transaction(
        self,
        ctx: CompanyContext,
        order_id: UUID,
        intent_id: str,
        event_type: str,
        idempotency_key: str,
    ) -> dict[str, Any]: ...

    def settle_commission_invoice_transaction(
        self,
        ctx: CompanyContext,
        invoice_id: UUID,
        intent_id: str,
        event_type: str,
        idempotency_key: str,
    ) -> dict[str, Any]: ...

    def settle_subscription_transaction(
        self,
        ctx: CompanyContext,
        reference_id: UUID,
        plan_code: str,
        intent_id: str,
        event_type: str,
        idempotency_key: str,
    ) -> dict[str, Any]: ...

    def settle_lookup_transaction(
        self,
        ctx: CompanyContext,
        lookup_order_id: UUID,
        intent_id: str,
        event_type: str,
        idempotency_key: str,
    ) -> dict[str, Any]: ...
