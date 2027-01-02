from __future__ import annotations

from datetime import date, datetime
from typing import Any, Protocol
from uuid import UUID

from app.shared_kernel.domain.ports import MailPort, TransactionHandle


class BillingRepositoryPort(Protocol):
    def record_commission_accrual(
        self,
        company_id: UUID,
        branch_id: UUID,
        branch_name: str,
        order_id: UUID,
        order_number: str,
        entry_type: str,
        gross_amount_cents: int,
        billing_month: str | None = None,
    ) -> dict[str, Any]: ...

    def generate_monthly_invoice(
        self,
        company_id: UUID,
        company_slug: str,
        billing_month: str | None = None,
    ) -> dict[str, Any]: ...

    def get_invoice(
        self,
        invoice_id: UUID,
        *,
        conn: TransactionHandle | None = None,
    ) -> dict[str, Any]: ...

    def list_company_invoices(self, company_id: UUID) -> list[dict[str, Any]]: ...

    def list_all_invoices(self, *, limit: int = 50) -> list[dict[str, Any]]: ...

    def list_company_billing(self, company_id: UUID) -> dict[str, Any]: ...

    def mark_invoice_paid(self, invoice_id: UUID, idempotency_key: str) -> dict[str, Any]: ...

    def mark_overdue_invoices(self, as_of_date: date | None = None) -> list[dict[str, Any]]: ...

    def render_printable_invoice_html(
        self,
        invoice: dict[str, Any],
        company_name: str,
        company_slug: str,
    ) -> str: ...

    def platform_revenue_summary(self) -> dict[str, Any]: ...


class OwnerBillingRepositoryPort(Protocol):
    def run_anniversary_billing(
        self,
        as_of: datetime | None = None,
        mail: MailPort | None = None,
    ) -> list[dict[str, Any]]: ...


class OwnerRetentionRepositoryPort(Protocol):
    def run_retention_sweep(
        self,
        as_of: datetime | None = None,
        mail: MailPort | None = None,
    ) -> dict[str, Any]: ...
