from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import text

from app.shared_kernel.domain.constants import ModuleKey, Permission
from app.shared_kernel.domain.exceptions import DomainError, ValidationError
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext
from app.shared_kernel.infrastructure.db.session import company_session
from app.shared_kernel.presentation.dependencies import (
    require_company_permission,
    require_module_enabled,
)
from app.shared_kernel.presentation.exception_handlers import raise_http_from_domain

router = APIRouter(prefix="/api/admin/accounting", tags=["accounting"])

DEFAULT_ACCOUNTS: tuple[tuple[str, str, str], ...] = (
    ("1120", "Bank & Payment Gateway Clearing", "asset"),
    ("1200", "Accounts Receivable", "asset"),
    ("2150", "Platform 1% Commission Payable", "liability"),
    ("4000", "Product Sales Revenue", "revenue"),
    ("4100", "Paid Lookup Service Revenue", "revenue"),
    ("4900", "Sales Returns & Refunds", "revenue"),
    ("5100", "SaaS Platform Subscription Expense", "expense"),
    ("5200", "Platform 1% GMV Commission Expense", "expense"),
)


class ManualJournalLine(BaseModel):
    account_code: str
    debit_cents: int = Field(default=0, ge=0)
    credit_cents: int = Field(default=0, ge=0)
    memo: str = ""


class ManualJournalRequest(BaseModel):
    branch_id: str | None = None
    description: str = Field(..., min_length=3, max_length=240)
    lines: list[ManualJournalLine] = Field(..., min_length=2)


class SqlAlchemyAccountingRepository:
    def seed_chart_of_accounts(self, ctx: CompanyContext) -> None:
        with company_session(ctx) as conn:
            for code, name, acc_type in DEFAULT_ACCOUNTS:
                conn.execute(
                    text(
                        "INSERT INTO chart_of_accounts (id, company_id, code, name, account_type) "
                        "VALUES (:id, :cid, :code, :name, :atype) ON CONFLICT (code) DO NOTHING"
                    ),
                    {
                        "id": uuid4(),
                        "cid": ctx.company_id,
                        "code": code,
                        "name": name,
                        "atype": acc_type,
                    },
                )

    def post_balanced_journal(
        self,
        ctx: CompanyContext,
        branch_id: UUID | None,
        reference_type: str,
        reference_id: UUID,
        description: str,
        lines: list[tuple[str, int, int, str]],
    ) -> dict[str, Any]:
        """Enforces real double-entry invariant: SUM(debit_cents) == SUM(credit_cents) > 0."""
        total_debit = sum(dr for _, dr, _, _ in lines)
        total_credit = sum(cr for _, _, cr, _ in lines)
        if total_debit <= 0 or total_debit != total_credit:
            raise ValidationError(
                f"Unbalanced journal entry: debit={total_debit} != credit={total_credit}"
            )

        entry_id = uuid4()
        entry_number = f"JE-{str(entry_id)[:8].upper()}"
        with company_session(ctx) as conn:
            conn.execute(
                text(
                    "INSERT INTO journal_entries "
                    "(id, company_id, branch_id, entry_number, reference_type, reference_id, "
                    "description) VALUES (:id, :cid, :bid, :num, :rtype, :rid, :desc)"
                ),
                {
                    "id": entry_id,
                    "cid": ctx.company_id,
                    "bid": branch_id,
                    "num": entry_number,
                    "rtype": reference_type,
                    "rid": reference_id,
                    "desc": description,
                },
            )
            for acc_code, dr, cr, memo in lines:
                conn.execute(
                    text(
                        "INSERT INTO journal_lines "
                        "(id, company_id, journal_entry_id, account_code, debit_cents, "
                        "credit_cents, memo) VALUES (:id, :cid, :jeid, :code, :dr, :cr, :memo)"
                    ),
                    {
                        "id": uuid4(),
                        "cid": ctx.company_id,
                        "jeid": entry_id,
                        "code": acc_code,
                        "dr": dr,
                        "cr": cr,
                        "memo": memo,
                    },
                )
        return {
            "id": str(entry_id),
            "entry_number": entry_number,
            "total_debit_cents": total_debit,
            "total_credit_cents": total_credit,
        }

    def get_ledger_and_trial_balance(self, ctx: CompanyContext) -> dict[str, Any]:
        with company_session(ctx) as conn:
            tb_rows = (
                conn.execute(
                    text(
                        "SELECT a.code, a.name, a.account_type, "
                        "COALESCE(SUM(l.debit_cents), 0) AS total_debit_cents, "
                        "COALESCE(SUM(l.credit_cents), 0) AS total_credit_cents "
                        "FROM chart_of_accounts a "
                        "LEFT JOIN journal_lines l ON l.account_code = a.code "
                        "GROUP BY a.code, a.name, a.account_type ORDER BY a.code ASC"
                    )
                )
                .mappings()
                .all()
            )
            entries = (
                conn.execute(
                    text(
                        "SELECT je.id, je.entry_number, je.reference_type, je.description, "
                        "je.entry_date, b.name AS branch_name, "
                        "COALESCE(SUM(l.debit_cents), 0) AS total_debit_cents, "
                        "COALESCE(SUM(l.credit_cents), 0) AS total_credit_cents "
                        "FROM journal_entries je "
                        "LEFT JOIN branches b ON b.id = je.branch_id "
                        "LEFT JOIN journal_lines l ON l.journal_entry_id = je.id "
                        "GROUP BY je.id, b.name ORDER BY je.created_at DESC LIMIT 30"
                    )
                )
                .mappings()
                .all()
            )

        tb: list[dict[str, Any]] = [
            {
                "code": str(r["code"]),
                "name": str(r["name"]),
                "account_type": str(r["account_type"]),
                "total_debit_cents": int(r["total_debit_cents"]),
                "total_credit_cents": int(r["total_credit_cents"]),
                "net_balance_cents": int(r["total_debit_cents"]) - int(r["total_credit_cents"]),
            }
            for r in tb_rows
        ]
        sum_dr = sum(int(r["total_debit_cents"]) for r in tb)
        sum_cr = sum(int(r["total_credit_cents"]) for r in tb)
        return {
            "balanced": sum_dr == sum_cr,
            "total_debit_cents": sum_dr,
            "total_credit_cents": sum_cr,
            "trial_balance": tb,
            "recent_entries": [
                {
                    **dict(e),
                    "id": str(e["id"]),
                    "entry_date": e["entry_date"].isoformat(),
                    "total_debit_cents": int(e["total_debit_cents"]),
                    "total_credit_cents": int(e["total_credit_cents"]),
                }
                for e in entries
            ],
        }


@router.get("/trial-balance")
def trial_balance(
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.ACCOUNTING)),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.ACCOUNTING_READ)),
) -> dict[str, Any]:
    return SqlAlchemyAccountingRepository().get_ledger_and_trial_balance(ctx)


@router.post("/journals", status_code=201)
def create_manual_journal(
    body: ManualJournalRequest,
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.ACCOUNTING)),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.ACCOUNTING_WRITE)),
) -> dict[str, Any]:
    bid = UUID(body.branch_id) if body.branch_id else None
    lines = [(ln.account_code, ln.debit_cents, ln.credit_cents, ln.memo) for ln in body.lines]
    try:
        return SqlAlchemyAccountingRepository().post_balanced_journal(
            ctx=ctx,
            branch_id=bid,
            reference_type="manual_adjustment",
            reference_id=uuid4(),
            description=body.description,
            lines=lines,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)
