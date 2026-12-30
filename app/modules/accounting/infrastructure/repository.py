from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.shared_kernel.domain.constants import ModuleKey, Permission
from app.shared_kernel.domain.exceptions import DomainError, ValidationError
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext
from app.shared_kernel.infrastructure.db.session import company_session
from app.shared_kernel.presentation.dependencies import (
    enforce_branch_scope,
    require_company_permission,
    require_module_enabled,
)
from app.shared_kernel.presentation.exception_handlers import raise_http_from_domain

router = APIRouter(prefix="/api/admin/accounting", tags=["accounting"])


def _parse_uuid(value: str, field_name: str) -> UUID:
    try:
        return UUID(value)
    except ValueError as exc:
        raise ValidationError(f"Invalid {field_name}: '{value}'") from exc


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
        try:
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
        except IntegrityError as exc:
            raise ValidationError("Invalid branch_id or account_code in journal entry") from exc
        return {
            "id": str(entry_id),
            "branch_id": str(branch_id) if branch_id else None,
            "entry_number": entry_number,
            "total_debit_cents": total_debit,
            "total_credit_cents": total_credit,
        }

    def get_trial_balance(
        self, ctx: CompanyContext, branch_id: str | None = None
    ) -> dict[str, Any]:
        branch_uuid = _parse_uuid(branch_id, "branch_id") if branch_id else None
        with company_session(ctx) as conn:
            if branch_uuid is not None:
                tb_rows = (
                    conn.execute(
                        text(
                            "SELECT a.code, a.name, a.account_type, "
                            "COALESCE(SUM(fl.debit_cents), 0) AS total_debit_cents, "
                            "COALESCE(SUM(fl.credit_cents), 0) AS total_credit_cents "
                            "FROM chart_of_accounts a "
                            "LEFT JOIN ("
                            "    SELECT l.account_code, l.debit_cents, l.credit_cents "
                            "    FROM journal_lines l "
                            "    JOIN journal_entries je ON je.id = l.journal_entry_id "
                            "    WHERE je.branch_id = :bid"
                            ") fl ON fl.account_code = a.code "
                            "GROUP BY a.code, a.name, a.account_type ORDER BY a.code ASC"
                        ),
                        {"bid": branch_uuid},
                    )
                    .mappings()
                    .all()
                )
                entries = (
                    conn.execute(
                        text(
                            "SELECT je.id, je.branch_id, je.entry_number, je.reference_type, "
                            "je.description, je.entry_date, b.name AS branch_name, "
                            "COALESCE(SUM(l.debit_cents), 0) AS total_debit_cents, "
                            "COALESCE(SUM(l.credit_cents), 0) AS total_credit_cents "
                            "FROM journal_entries je "
                            "LEFT JOIN branches b ON b.id = je.branch_id "
                            "LEFT JOIN journal_lines l ON l.journal_entry_id = je.id "
                            "WHERE je.branch_id = :bid "
                            "GROUP BY je.id, b.name ORDER BY je.created_at DESC LIMIT 30"
                        ),
                        {"bid": branch_uuid},
                    )
                    .mappings()
                    .all()
                )
            else:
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
                            "SELECT je.id, je.branch_id, je.entry_number, je.reference_type, "
                            "je.description, je.entry_date, b.name AS branch_name, "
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
                    "branch_id": str(e["branch_id"]) if e["branch_id"] else None,
                    "entry_date": e["entry_date"].isoformat(),
                    "total_debit_cents": int(e["total_debit_cents"]),
                    "total_credit_cents": int(e["total_credit_cents"]),
                }
                for e in entries
            ],
        }

    def get_ledger_and_trial_balance(
        self, ctx: CompanyContext, branch_id: str | None = None
    ) -> dict[str, Any]:
        return self.get_trial_balance(ctx, branch_id=branch_id)


@router.get("/trial-balance")
def trial_balance(
    branch_id: str | None = None,
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.ACCOUNTING)),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.ACCOUNTING_READ)),
) -> dict[str, Any]:
    effective_branch = enforce_branch_scope(principal, ctx.slug, branch_id)
    try:
        return SqlAlchemyAccountingRepository().get_trial_balance(ctx, branch_id=effective_branch)
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.post("/journals", status_code=201)
def create_manual_journal(
    body: ManualJournalRequest,
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.ACCOUNTING)),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.ACCOUNTING_WRITE)),
) -> dict[str, Any]:
    effective_branch = enforce_branch_scope(principal, ctx.slug, body.branch_id)
    lines = [(ln.account_code, ln.debit_cents, ln.credit_cents, ln.memo) for ln in body.lines]
    try:
        bid = _parse_uuid(effective_branch, "branch_id") if effective_branch else None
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
