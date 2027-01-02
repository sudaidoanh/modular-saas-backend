from __future__ import annotations

from datetime import date, datetime
from typing import Any
from uuid import UUID

from app.platform.billing.domain.ports import BillingRepositoryPort
from app.platform.billing.domain.rules import (
    calculate_commission_cents as _calculate_commission_cents,
)
from app.shared_kernel.domain.constants import PLATFORM_COMMISSION_RATE_BPS
from app.shared_kernel.domain.ports import MailPort


def _billing_repo() -> BillingRepositoryPort:
    from app.platform.billing.wiring import get_billing_repository_port

    return get_billing_repository_port()


def calculate_commission_cents(
    amount_cents: int,
    rate_bps: int = PLATFORM_COMMISSION_RATE_BPS,
) -> int:
    return _calculate_commission_cents(amount_cents, rate_bps)


def record_commission_accrual(
    company_id: UUID,
    branch_id: UUID,
    branch_name: str,
    order_id: UUID,
    order_number: str,
    entry_type: str,
    gross_amount_cents: int,
    billing_month: str | None = None,
) -> dict[str, Any]:
    return _billing_repo().record_commission_accrual(
        company_id=company_id,
        branch_id=branch_id,
        branch_name=branch_name,
        order_id=order_id,
        order_number=order_number,
        entry_type=entry_type,
        gross_amount_cents=gross_amount_cents,
        billing_month=billing_month,
    )


def generate_monthly_invoice(
    company_id: UUID,
    company_slug: str,
    billing_month: str | None = None,
) -> dict[str, Any]:
    return _billing_repo().generate_monthly_invoice(
        company_id=company_id,
        company_slug=company_slug,
        billing_month=billing_month,
    )


def list_company_invoices(company_id: UUID) -> list[dict[str, Any]]:
    return _billing_repo().list_company_invoices(company_id)


def list_company_billing(company_id: UUID) -> dict[str, Any]:
    return _billing_repo().list_company_billing(company_id)


def list_all_invoices(*, limit: int = 50) -> list[dict[str, Any]]:
    return _billing_repo().list_all_invoices(limit=limit)


def get_invoice_by_id(invoice_id: UUID) -> dict[str, Any]:
    return _billing_repo().get_invoice(invoice_id)


def mark_invoice_paid(invoice_id: UUID, idempotency_key: str) -> dict[str, Any]:
    return _billing_repo().mark_invoice_paid(invoice_id, idempotency_key)


def mark_overdue_invoices(as_of_date: date | None = None) -> list[dict[str, Any]]:
    return _billing_repo().mark_overdue_invoices(as_of_date)


def render_printable_invoice_html(
    invoice: dict[str, Any],
    company_name: str,
    company_slug: str,
) -> str:
    return _billing_repo().render_printable_invoice_html(invoice, company_name, company_slug)


def platform_revenue_summary() -> dict[str, Any]:
    return _billing_repo().platform_revenue_summary()


def close_month_for_all_companies(billing_month: str | None = None) -> list[dict[str, object]]:
    from app.platform.billing.wiring import build_monthly_close_service

    return build_monthly_close_service().close_month_for_all_companies(billing_month)


def run_anniversary_billing_sweep(
    as_of: datetime | None = None,
    mail: MailPort | None = None,
) -> list[dict[str, Any]]:
    from app.platform.billing.wiring import build_anniversary_billing_service

    return build_anniversary_billing_service().run_cycle(
        as_of=as_of,
        mail=mail,
        use_default_mail=False,
    )


def run_retention_sweep(
    as_of: datetime | None = None,
    mail: MailPort | None = None,
) -> dict[str, Any]:
    from app.platform.billing.wiring import build_retention_worker_service

    return build_retention_worker_service().run_sweep(
        as_of=as_of,
        mail=mail,
        use_default_mail=False,
    )
