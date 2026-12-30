from __future__ import annotations

import re
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import Connection, text
from sqlalchemy.exc import IntegrityError

from app.organization.audit.infrastructure.repository import SqlAlchemyAuditRepository
from app.shared_kernel.domain.constants import ModuleKey, Permission
from app.shared_kernel.domain.exceptions import (
    ConflictError,
    DomainError,
    NotFoundError,
    ValidationError,
)
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext
from app.shared_kernel.infrastructure.db.session import company_session
from app.shared_kernel.presentation.dependencies import (
    enforce_branch_scope,
    require_company_permission,
    require_module_enabled,
)
from app.shared_kernel.presentation.exception_handlers import raise_http_from_domain

router = APIRouter(prefix="/api/admin/accounting", tags=["accounting"])

PERIOD_MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


def _parse_uuid(value: str, field_name: str) -> UUID:
    try:
        return UUID(value)
    except ValueError as exc:
        raise ValidationError(f"Invalid {field_name}: '{value}'") from exc


def _build_entry_filters(
    branch_uuid: UUID | None,
    date_from: date | None,
    date_to: date | None,
) -> tuple[str, dict[str, Any]]:
    if date_from is not None and date_to is not None and date_from > date_to:
        raise ValidationError(
            f"Invalid date range: date_from ({date_from.isoformat()}) "
            f"is after date_to ({date_to.isoformat()})"
        )
    clauses: list[str] = []
    params: dict[str, Any] = {}
    if branch_uuid is not None:
        clauses.append("je.branch_id = :bid")
        params["bid"] = branch_uuid
    if date_from is not None:
        clauses.append("je.entry_date >= :dfrom")
        params["dfrom"] = date_from
    if date_to is not None:
        clauses.append("je.entry_date <= :dto")
        params["dto"] = date_to
    where_clause = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    return where_clause, params


DEFAULT_ACCOUNTS: tuple[tuple[str, str, str], ...] = (
    ("1120", "Bank & Payment Gateway Clearing", "asset"),
    ("1200", "Accounts Receivable", "asset"),
    ("2150", "Platform 1% Commission Payable", "liability"),
    ("2200", "Accrued Payroll Payable", "liability"),
    ("3100", "Retained Earnings & Equity", "equity"),
    ("4000", "Product Sales Revenue", "revenue"),
    ("4100", "Paid Lookup Service Revenue", "revenue"),
    ("4900", "Sales Returns & Refunds", "revenue"),
    ("5100", "SaaS Platform Subscription Expense", "expense"),
    ("5200", "Platform 1% GMV Commission Expense", "expense"),
    ("5300", "Employee Payroll Expense", "expense"),
)


class ManualJournalLine(BaseModel):
    account_code: str
    debit_cents: int = Field(default=0, ge=0)
    credit_cents: int = Field(default=0, ge=0)
    memo: str = ""


class ManualJournalRequest(BaseModel):
    branch_id: str | None = None
    description: str = Field(..., min_length=3, max_length=240)
    entry_date: date | None = None
    lines: list[ManualJournalLine] = Field(..., min_length=2)


class PeriodLockCreateRequest(BaseModel):
    period_month: str = Field(..., pattern=r"^\d{4}-(0[1-9]|1[0-2])$")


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

    def _query_account_sums(
        self,
        conn: Connection,
        where_clause: str,
        params: dict[str, Any],
    ) -> list[dict[str, Any]]:
        rows = (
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
                    f"    {where_clause}"
                    ") fl ON fl.account_code = a.code "
                    "GROUP BY a.code, a.name, a.account_type ORDER BY a.code ASC"
                ),
                params,
            )
            .mappings()
            .all()
        )
        return [dict(r) for r in rows]

    def _post_balanced_journal_on_conn(
        self,
        conn: Connection,
        ctx: CompanyContext,
        branch_id: UUID | None,
        reference_type: str,
        reference_id: UUID,
        description: str,
        lines: list[tuple[str, int, int, str]],
        effective_date: date,
        total_debit: int,
        total_credit: int,
    ) -> dict[str, Any]:
        period_month = effective_date.strftime("%Y-%m")
        entry_id = uuid4()
        entry_number = f"JE-{str(entry_id)[:8].upper()}"
        try:
            locked = conn.execute(
                text("SELECT 1 FROM accounting_period_locks WHERE period_month = :pm"),
                {"pm": period_month},
            ).first()
            if locked:
                raise ValidationError(
                    f"Accounting period '{period_month}' is locked; cannot post entries "
                    f"dated {effective_date.isoformat()}"
                )

            conn.execute(
                text(
                    "INSERT INTO journal_entries "
                    "(id, company_id, branch_id, entry_number, reference_type, reference_id, "
                    "description, entry_date) "
                    "VALUES (:id, :cid, :bid, :num, :rtype, :rid, :desc, :edate)"
                ),
                {
                    "id": entry_id,
                    "cid": ctx.company_id,
                    "bid": branch_id,
                    "num": entry_number,
                    "rtype": reference_type,
                    "rid": reference_id,
                    "desc": description,
                    "edate": effective_date,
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
            "entry_date": effective_date.isoformat(),
            "total_debit_cents": total_debit,
            "total_credit_cents": total_credit,
        }

    def post_balanced_journal(
        self,
        ctx: CompanyContext,
        branch_id: UUID | None,
        reference_type: str,
        reference_id: UUID,
        description: str,
        lines: list[tuple[str, int, int, str]],
        entry_date: date | None = None,
        conn: Connection | None = None,
    ) -> dict[str, Any]:
        """Enforces real double-entry invariant: SUM(debit_cents) == SUM(credit_cents) > 0."""
        total_debit = sum(dr for _, dr, _, _ in lines)
        total_credit = sum(cr for _, _, cr, _ in lines)
        if total_debit <= 0 or total_debit != total_credit:
            raise ValidationError(
                f"Unbalanced journal entry: debit={total_debit} != credit={total_credit}"
            )

        effective_date = entry_date or datetime.now(UTC).date()
        if conn is not None:
            return self._post_balanced_journal_on_conn(
                conn=conn,
                ctx=ctx,
                branch_id=branch_id,
                reference_type=reference_type,
                reference_id=reference_id,
                description=description,
                lines=lines,
                effective_date=effective_date,
                total_debit=total_debit,
                total_credit=total_credit,
            )

        with company_session(ctx) as session_conn:
            return self._post_balanced_journal_on_conn(
                conn=session_conn,
                ctx=ctx,
                branch_id=branch_id,
                reference_type=reference_type,
                reference_id=reference_id,
                description=description,
                lines=lines,
                effective_date=effective_date,
                total_debit=total_debit,
                total_credit=total_credit,
            )

    def get_trial_balance(
        self,
        ctx: CompanyContext,
        branch_id: str | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
    ) -> dict[str, Any]:
        branch_uuid = _parse_uuid(branch_id, "branch_id") if branch_id else None
        where_clause, params = _build_entry_filters(branch_uuid, date_from, date_to)
        with company_session(ctx) as conn:
            tb_rows = self._query_account_sums(conn, where_clause, params)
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
                        f"{where_clause} "
                        "GROUP BY je.id, b.name ORDER BY je.created_at DESC LIMIT 30"
                    ),
                    params,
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

    def get_financial_statements(
        self,
        ctx: CompanyContext,
        branch_id: str | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
    ) -> dict[str, Any]:
        branch_uuid = _parse_uuid(branch_id, "branch_id") if branch_id else None
        where_clause, params = _build_entry_filters(branch_uuid, date_from, date_to)
        with company_session(ctx) as conn:
            rows = self._query_account_sums(conn, where_clause, params)

        revenue_accounts: list[dict[str, Any]] = []
        expense_accounts: list[dict[str, Any]] = []
        asset_accounts: list[dict[str, Any]] = []
        liability_accounts: list[dict[str, Any]] = []
        equity_accounts: list[dict[str, Any]] = []

        for r in rows:
            acc_type = str(r["account_type"])
            debit_cents = int(r["total_debit_cents"])
            credit_cents = int(r["total_credit_cents"])
            if acc_type in {"asset", "expense"}:
                balance_cents = debit_cents - credit_cents
            else:
                balance_cents = credit_cents - debit_cents

            item = {
                "code": str(r["code"]),
                "name": str(r["name"]),
                "account_type": acc_type,
                "debit_cents": debit_cents,
                "credit_cents": credit_cents,
                "balance_cents": balance_cents,
            }
            if acc_type == "revenue":
                revenue_accounts.append(item)
            elif acc_type == "expense":
                expense_accounts.append(item)
            elif acc_type == "asset":
                asset_accounts.append(item)
            elif acc_type == "liability":
                liability_accounts.append(item)
            elif acc_type == "equity":
                equity_accounts.append(item)

        total_revenue_cents = sum(int(a["balance_cents"]) for a in revenue_accounts)
        total_expense_cents = sum(int(a["balance_cents"]) for a in expense_accounts)
        net_income_cents = total_revenue_cents - total_expense_cents

        total_assets_cents = sum(int(a["balance_cents"]) for a in asset_accounts)
        total_liabilities_cents = sum(int(a["balance_cents"]) for a in liability_accounts)
        total_equity_cents = sum(int(a["balance_cents"]) for a in equity_accounts)
        total_equity_plus_net_income_cents = total_equity_cents + net_income_cents
        balanced = total_assets_cents == (
            total_liabilities_cents + total_equity_plus_net_income_cents
        )

        return {
            "branch_id": str(branch_uuid) if branch_uuid else None,
            "date_from": date_from.isoformat() if date_from else None,
            "date_to": date_to.isoformat() if date_to else None,
            "profit_and_loss": {
                "revenue_accounts": revenue_accounts,
                "expense_accounts": expense_accounts,
                "total_revenue_cents": total_revenue_cents,
                "total_expense_cents": total_expense_cents,
                "net_income_cents": net_income_cents,
            },
            "balance_sheet": {
                "asset_accounts": asset_accounts,
                "liability_accounts": liability_accounts,
                "equity_accounts": equity_accounts,
                "total_assets_cents": total_assets_cents,
                "total_liabilities_cents": total_liabilities_cents,
                "total_equity_cents": total_equity_cents,
                "net_income_cents": net_income_cents,
                "total_equity_plus_net_income_cents": total_equity_plus_net_income_cents,
                "balanced": balanced,
            },
        }

    def list_period_locks(self, ctx: CompanyContext) -> list[dict[str, Any]]:
        with company_session(ctx) as conn:
            rows = (
                conn.execute(
                    text(
                        "SELECT id, period_month, locked_by_email, locked_at "
                        "FROM accounting_period_locks ORDER BY period_month DESC"
                    )
                )
                .mappings()
                .all()
            )
            return [
                {
                    "id": str(r["id"]),
                    "period_month": str(r["period_month"]),
                    "locked_by_email": str(r["locked_by_email"]),
                    "locked_at": r["locked_at"].isoformat(),
                }
                for r in rows
            ]

    def create_period_lock(
        self,
        ctx: CompanyContext,
        period_month: str,
        locked_by_email: str,
        actor_role: str = "",
    ) -> dict[str, Any]:
        if not PERIOD_MONTH_RE.match(period_month):
            raise ValidationError(f"Invalid period_month '{period_month}': expected YYYY-MM")
        try:
            with company_session(ctx) as conn:
                row = (
                    conn.execute(
                        text(
                            "INSERT INTO accounting_period_locks "
                            "(id, company_id, period_month, locked_by_email) "
                            "VALUES (:id, :cid, :pm, :email) "
                            "RETURNING id, period_month, locked_by_email, locked_at"
                        ),
                        {
                            "id": uuid4(),
                            "cid": ctx.company_id,
                            "pm": period_month,
                            "email": locked_by_email,
                        },
                    )
                    .mappings()
                    .one()
                )
                SqlAlchemyAuditRepository().record_event(
                    ctx=ctx,
                    actor_email=locked_by_email,
                    actor_role=actor_role,
                    action="accounting.period_lock",
                    resource_type="accounting_period_lock",
                    resource_id=period_month,
                    metadata={
                        "lock_id": str(row["id"]),
                        "period_month": period_month,
                    },
                    branch_id=None,
                    conn=conn,
                )
        except IntegrityError as exc:
            raise ConflictError(f"Accounting period '{period_month}' is already locked") from exc
        return {
            "id": str(row["id"]),
            "period_month": str(row["period_month"]),
            "locked_by_email": str(row["locked_by_email"]),
            "locked_at": row["locked_at"].isoformat(),
        }

    def delete_period_lock(
        self,
        ctx: CompanyContext,
        period_month: str,
        actor_email: str = "system",
        actor_role: str = "",
    ) -> None:
        if not PERIOD_MONTH_RE.match(period_month):
            raise ValidationError(f"Invalid period_month '{period_month}': expected YYYY-MM")
        with company_session(ctx) as conn:
            deleted = conn.execute(
                text("DELETE FROM accounting_period_locks WHERE period_month = :pm RETURNING id"),
                {"pm": period_month},
            ).first()
            if not deleted:
                raise NotFoundError(f"Accounting period lock '{period_month}' not found")
            SqlAlchemyAuditRepository().record_event(
                ctx=ctx,
                actor_email=actor_email,
                actor_role=actor_role,
                action="accounting.period_unlock",
                resource_type="accounting_period_lock",
                resource_id=period_month,
                metadata={
                    "lock_id": str(deleted[0]),
                    "period_month": period_month,
                },
                branch_id=None,
                conn=conn,
            )

    def get_ledger_and_trial_balance(
        self,
        ctx: CompanyContext,
        branch_id: str | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
    ) -> dict[str, Any]:
        return self.get_trial_balance(
            ctx, branch_id=branch_id, date_from=date_from, date_to=date_to
        )


@router.get("/trial-balance")
def trial_balance(
    branch_id: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.ACCOUNTING)),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.ACCOUNTING_READ)),
) -> dict[str, Any]:
    effective_branch = enforce_branch_scope(principal, ctx.slug, branch_id)
    try:
        return SqlAlchemyAccountingRepository().get_trial_balance(
            ctx, branch_id=effective_branch, date_from=date_from, date_to=date_to
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.get("/statements")
def financial_statements(
    branch_id: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.ACCOUNTING)),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.ACCOUNTING_READ)),
) -> dict[str, Any]:
    effective_branch = enforce_branch_scope(principal, ctx.slug, branch_id)
    try:
        return SqlAlchemyAccountingRepository().get_financial_statements(
            ctx, branch_id=effective_branch, date_from=date_from, date_to=date_to
        )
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
            entry_date=body.entry_date,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.get("/period-locks")
def list_period_locks(
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.ACCOUNTING)),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.ACCOUNTING_READ)),
) -> list[dict[str, Any]]:
    try:
        return SqlAlchemyAccountingRepository().list_period_locks(ctx)
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.post("/period-locks", status_code=201)
def create_period_lock(
    body: PeriodLockCreateRequest,
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.ACCOUNTING)),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.ACCOUNTING_WRITE)),
) -> dict[str, Any]:
    role = principal.role_for_company(ctx.slug)
    try:
        return SqlAlchemyAccountingRepository().create_period_lock(
            ctx,
            period_month=body.period_month,
            locked_by_email=principal.email,
            actor_role=role.value if role else "",
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.delete("/period-locks/{period_month}", status_code=204)
def delete_period_lock(
    period_month: str,
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.ACCOUNTING)),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.ACCOUNTING_WRITE)),
) -> None:
    role = principal.role_for_company(ctx.slug)
    try:
        SqlAlchemyAccountingRepository().delete_period_lock(
            ctx,
            period_month=period_month,
            actor_email=principal.email,
            actor_role=role.value if role else "",
        )
    except DomainError as exc:
        raise_http_from_domain(exc)
