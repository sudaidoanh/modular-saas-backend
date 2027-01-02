from __future__ import annotations

from collections.abc import Iterable
from datetime import date
from typing import Any
from uuid import UUID

from app.modules.accounting.domain.ports import AccountingRepositoryPort
from app.shared_kernel.domain.ports import TransactionHandle
from app.shared_kernel.domain.value_objects import CompanyContext


def _accounting_repo() -> AccountingRepositoryPort:
    from app.modules.accounting.wiring import get_accounting_repository_port

    return get_accounting_repository_port()


def ensure_default_chart_of_accounts(
    ctx: CompanyContext,
    *,
    conn: TransactionHandle | None = None,
) -> None:
    _accounting_repo().seed_chart_of_accounts(ctx, conn=conn)


def post_order_payment_journal(
    ctx: CompanyContext,
    *,
    branch_id: UUID | None,
    order_id: UUID,
    order_number: str,
    total_cents: int,
    commission_cents: int,
    conn: TransactionHandle | None = None,
) -> dict[str, Any]:
    sale_lines: list[tuple[str, int, int, str]] = [
        ("1120", total_cents, 0, f"Gateway settlement {order_number}"),
        ("4000", 0, total_cents, f"Product sales revenue {order_number}"),
    ]
    if commission_cents > 0:
        sale_lines.append(("5200", commission_cents, 0, "Platform 1% GMV commission expense"))
        sale_lines.append(
            ("2150", 0, commission_cents, "Platform 1% GMV commission payable (due 1st)")
        )
    return _accounting_repo().post_balanced_journal(
        ctx=ctx,
        branch_id=branch_id,
        reference_type="commerce_order_paid",
        reference_id=order_id,
        description=f"Order {order_number} paid + 1% platform commission accrual",
        lines=sale_lines,
        conn=conn,
    )


def post_order_refund_journal(
    ctx: CompanyContext,
    *,
    branch_id: UUID | None,
    order_id: UUID,
    order_number: str,
    refund_cents: int,
    commission_reversal_cents: int,
    reference_id: UUID | None = None,
    reference_type: str = "commerce_order_refunded",
    description: str | None = None,
    entry_date: date | None = None,
    conn: TransactionHandle | None = None,
) -> dict[str, Any]:
    refund_lines: list[tuple[str, int, int, str]] = [
        ("4900", refund_cents, 0, f"Customer refund {order_number}"),
        ("1120", 0, refund_cents, f"Cash refund payout {order_number}"),
    ]
    if commission_reversal_cents > 0:
        refund_lines.append(
            ("2150", commission_reversal_cents, 0, "Reversal of 1% commission payable")
        )
        refund_lines.append(
            ("5200", 0, commission_reversal_cents, "Reversal of 1% commission expense")
        )
    return _accounting_repo().post_balanced_journal(
        ctx=ctx,
        branch_id=branch_id,
        reference_type=reference_type,
        reference_id=reference_id or order_id,
        description=description or f"Order {order_number} refunded + 1% commission reversal",
        lines=refund_lines,
        entry_date=entry_date,
        conn=conn,
    )


def post_lookup_fee_journal(
    ctx: CompanyContext,
    *,
    lookup_order_id: UUID,
    record_code: str,
    fee_cents: int,
    conn: TransactionHandle | None = None,
) -> dict[str, Any]:
    return _accounting_repo().post_balanced_journal(
        ctx=ctx,
        branch_id=None,
        reference_type="paid_lookup",
        reference_id=lookup_order_id,
        description=f"Paid lookup verification for {record_code}",
        lines=[
            ("1120", fee_cents, 0, f"Lookup fee {record_code}"),
            ("4100", 0, fee_cents, f"Paid lookup revenue {record_code}"),
        ],
        conn=conn,
    )


def post_payroll_journal(
    ctx: CompanyContext,
    *,
    branch_id: UUID | None,
    payroll_run_id: UUID,
    pay_month: str,
    branch_name: str,
    employee_count: int,
    total_salary_cents: int,
    entry_date: date | None = None,
    conn: TransactionHandle | None = None,
) -> dict[str, Any]:
    return _accounting_repo().post_balanced_journal(
        ctx=ctx,
        branch_id=branch_id,
        reference_type="hrm_payroll_run",
        reference_id=payroll_run_id,
        description=f"Monthly Payroll {pay_month} — {branch_name} ({employee_count} staff)",
        lines=[
            ("5300", total_salary_cents, 0, f"Payroll expense {pay_month}"),
            ("1120", 0, total_salary_cents, f"Payroll bank disbursement {pay_month}"),
        ],
        entry_date=entry_date,
        conn=conn,
    )


def post_commission_invoice_payment_journal(
    ctx: CompanyContext,
    *,
    invoice_id: UUID,
    invoice_number: str,
    due_cents: int,
    commission_due_cents: int,
    conn: TransactionHandle | None = None,
) -> dict[str, Any]:
    journal_lines: list[tuple[str, int, int, str]] = []
    comm_debit = min(commission_due_cents, due_cents)
    sub_debit = due_cents - comm_debit
    if comm_debit > 0:
        journal_lines.append(("2150", comm_debit, 0, f"Clear payable {invoice_number}"))
    if sub_debit > 0:
        journal_lines.append(
            ("5100", sub_debit, 0, f"Platform subscription & modules fee {invoice_number}")
        )
    journal_lines.append(("1120", 0, due_cents, f"Paid platform invoice {invoice_number}"))
    return _accounting_repo().post_balanced_journal(
        ctx=ctx,
        branch_id=None,
        reference_type="platform_commission_paid",
        reference_id=invoice_id,
        description=f"Settled Platform Billing Invoice {invoice_number}",
        lines=journal_lines,
        conn=conn,
    )


def post_subscription_payment_journal(
    ctx: CompanyContext,
    *,
    reference_id: UUID,
    plan_name: str,
    amount_cents: int,
    conn: TransactionHandle | None = None,
) -> dict[str, Any]:
    return _accounting_repo().post_balanced_journal(
        ctx=ctx,
        branch_id=None,
        reference_type="platform_subscription",
        reference_id=reference_id,
        description=f"Platform subscription plan '{plan_name}'",
        lines=[
            ("5100", amount_cents, 0, f"SaaS Subscription ({plan_name})"),
            ("1120", 0, amount_cents, f"Paid platform subscription ({plan_name})"),
        ],
        conn=conn,
    )


def get_journal_entry_numbers_by_ids(
    ctx: CompanyContext,
    entry_ids: Iterable[UUID],
    *,
    conn: TransactionHandle | None = None,
) -> dict[UUID, str]:
    return _accounting_repo().get_journal_entry_numbers_by_ids(ctx, entry_ids, conn=conn)


def count_journal_entries(
    ctx: CompanyContext,
    *,
    conn: TransactionHandle | None = None,
) -> int:
    return _accounting_repo().count_journal_entries(ctx, conn=conn)
