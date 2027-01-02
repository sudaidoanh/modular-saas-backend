from __future__ import annotations

import re
from collections.abc import Iterable
from contextlib import nullcontext
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Connection, delete, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.sql.elements import ColumnElement

from app.modules.accounting.infrastructure.models import (
    AccountingPeriodLockModel,
    ChartOfAccountModel,
    JournalEntryModel,
    JournalLineModel,
)
from app.organization.audit import public as audit_public
from app.organization.branches.public import get_branches_by_ids
from app.shared_kernel.domain.exceptions import (
    ConflictError,
    NotFoundError,
    ValidationError,
)
from app.shared_kernel.domain.ports import TransactionHandle
from app.shared_kernel.domain.value_objects import CompanyContext
from app.shared_kernel.infrastructure.db.orm import orm_session
from app.shared_kernel.infrastructure.db.pg_introspection import table_exists
from app.shared_kernel.infrastructure.db.session import (
    company_read_only_session,
    company_session,
    narrow_connection,
)

PERIOD_MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


def _parse_uuid(value: str, field_name: str) -> UUID:
    try:
        return UUID(value)
    except ValueError as exc:
        raise ValidationError(f"Invalid {field_name}: '{value}'") from exc


def _build_entry_conditions(
    branch_uuid: UUID | None,
    date_from: date | None,
    date_to: date | None,
) -> list[ColumnElement[bool]]:
    if date_from is not None and date_to is not None and date_from > date_to:
        raise ValidationError(
            f"Invalid date range: date_from ({date_from.isoformat()}) "
            f"is after date_to ({date_to.isoformat()})"
        )
    conditions: list[ColumnElement[bool]] = []
    if branch_uuid is not None:
        conditions.append(JournalEntryModel.branch_id == branch_uuid)
    if date_from is not None:
        conditions.append(JournalEntryModel.entry_date >= date_from)
    if date_to is not None:
        conditions.append(JournalEntryModel.entry_date <= date_to)
    return conditions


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


class SqlAlchemyAccountingRepository:
    def seed_chart_of_accounts(
        self, ctx: CompanyContext, *, conn: TransactionHandle | None = None
    ) -> None:
        narrowed = narrow_connection(conn)

        def _seed(active_conn: Connection) -> None:
            db = orm_session(active_conn)
            for code, name, acc_type in DEFAULT_ACCOUNTS:
                db.execute(
                    pg_insert(ChartOfAccountModel)
                    .values(
                        id=uuid4(),
                        company_id=ctx.company_id,
                        code=code,
                        name=name,
                        account_type=acc_type,
                    )
                    .on_conflict_do_nothing(index_elements=[ChartOfAccountModel.code])
                )

        if narrowed is not None:
            _seed(narrowed)
            return
        with company_session(ctx) as session_conn:
            _seed(session_conn)

    @staticmethod
    def _query_account_sums(
        conn: Connection,
        conditions: list[ColumnElement[bool]],
    ) -> list[dict[str, Any]]:
        filtered_lines = (
            select(
                JournalLineModel.account_code.label("account_code"),
                JournalLineModel.debit_cents.label("debit_cents"),
                JournalLineModel.credit_cents.label("credit_cents"),
            )
            .join(JournalEntryModel, JournalEntryModel.id == JournalLineModel.journal_entry_id)
            .where(*conditions)
            .subquery()
        )
        stmt = (
            select(
                ChartOfAccountModel.code,
                ChartOfAccountModel.name,
                ChartOfAccountModel.account_type,
                func.coalesce(func.sum(filtered_lines.c.debit_cents), 0).label("total_debit_cents"),
                func.coalesce(func.sum(filtered_lines.c.credit_cents), 0).label(
                    "total_credit_cents"
                ),
            )
            .outerjoin(
                filtered_lines,
                filtered_lines.c.account_code == ChartOfAccountModel.code,
            )
            .group_by(
                ChartOfAccountModel.code,
                ChartOfAccountModel.name,
                ChartOfAccountModel.account_type,
            )
            .order_by(ChartOfAccountModel.code.asc())
        )
        rows = orm_session(conn).execute(stmt).mappings().all()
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
        db = orm_session(conn)
        try:
            locked = db.scalar(
                select(AccountingPeriodLockModel.id).where(
                    AccountingPeriodLockModel.period_month == period_month
                )
            )
            if locked is not None:
                raise ValidationError(
                    f"Accounting period '{period_month}' is locked; cannot post entries "
                    f"dated {effective_date.isoformat()}"
                )

            db.add(
                JournalEntryModel(
                    id=entry_id,
                    company_id=ctx.company_id,
                    branch_id=branch_id,
                    entry_number=entry_number,
                    reference_type=reference_type,
                    reference_id=reference_id,
                    description=description,
                    entry_date=effective_date,
                )
            )
            db.flush()
            for acc_code, dr, cr, memo in lines:
                db.add(
                    JournalLineModel(
                        id=uuid4(),
                        company_id=ctx.company_id,
                        journal_entry_id=entry_id,
                        account_code=acc_code,
                        debit_cents=dr,
                        credit_cents=cr,
                        memo=memo,
                    )
                )
            db.flush()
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
        conn: TransactionHandle | None = None,
    ) -> dict[str, Any]:
        """Enforces real double-entry invariant: SUM(debit_cents) == SUM(credit_cents) > 0."""
        total_debit = sum(dr for _, dr, _, _ in lines)
        total_credit = sum(cr for _, _, cr, _ in lines)
        if total_debit <= 0 or total_debit != total_credit:
            raise ValidationError(
                f"Unbalanced journal entry: debit={total_debit} != credit={total_credit}"
            )

        effective_date = entry_date or datetime.now(UTC).date()
        narrowed = narrow_connection(conn)
        if narrowed is not None:
            return self._post_balanced_journal_on_conn(
                conn=narrowed,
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
        conditions = _build_entry_conditions(branch_uuid, date_from, date_to)
        with company_read_only_session(ctx) as conn:
            tb_rows = self._query_account_sums(conn, conditions)
            entries_stmt = (
                select(
                    JournalEntryModel.id,
                    JournalEntryModel.branch_id,
                    JournalEntryModel.entry_number,
                    JournalEntryModel.reference_type,
                    JournalEntryModel.description,
                    JournalEntryModel.entry_date,
                    func.coalesce(func.sum(JournalLineModel.debit_cents), 0).label(
                        "total_debit_cents"
                    ),
                    func.coalesce(func.sum(JournalLineModel.credit_cents), 0).label(
                        "total_credit_cents"
                    ),
                )
                .outerjoin(
                    JournalLineModel,
                    JournalLineModel.journal_entry_id == JournalEntryModel.id,
                )
                .where(*conditions)
                .group_by(JournalEntryModel.id)
                .order_by(JournalEntryModel.created_at.desc())
                .limit(30)
            )
            entries = orm_session(conn).execute(entries_stmt).mappings().all()
            branch_ids = [e["branch_id"] for e in entries if e["branch_id"] is not None]
            branches_by_id = get_branches_by_ids(ctx, branch_ids, conn=conn) if branch_ids else {}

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
                    "id": str(e["id"]),
                    "branch_id": str(e["branch_id"]) if e["branch_id"] else None,
                    "entry_number": str(e["entry_number"]),
                    "reference_type": str(e["reference_type"]),
                    "description": str(e["description"]),
                    "entry_date": e["entry_date"].isoformat(),
                    "branch_name": (
                        str(branches_by_id[e["branch_id"]]["name"])
                        if e["branch_id"] in branches_by_id
                        else None
                    ),
                    "total_debit_cents": int(e["total_debit_cents"]),
                    "total_credit_cents": int(e["total_credit_cents"]),
                }
                for e in entries
            ],
        }

    def list_journals_paginated(
        self,
        ctx: CompanyContext,
        *,
        branch_id: str | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        branch_uuid = _parse_uuid(branch_id, "branch_id") if branch_id else None
        conditions = _build_entry_conditions(branch_uuid, date_from, date_to)
        offset = (page - 1) * page_size
        with company_read_only_session(ctx) as conn:
            db = orm_session(conn)
            total_count = int(
                db.scalar(select(func.count()).select_from(JournalEntryModel).where(*conditions))
                or 0
            )
            stmt = (
                select(
                    JournalEntryModel.id,
                    JournalEntryModel.branch_id,
                    JournalEntryModel.entry_number,
                    JournalEntryModel.reference_type,
                    JournalEntryModel.description,
                    JournalEntryModel.entry_date,
                    JournalEntryModel.created_at,
                    func.coalesce(func.sum(JournalLineModel.debit_cents), 0).label(
                        "total_debit_cents"
                    ),
                    func.coalesce(func.sum(JournalLineModel.credit_cents), 0).label(
                        "total_credit_cents"
                    ),
                )
                .outerjoin(
                    JournalLineModel,
                    JournalLineModel.journal_entry_id == JournalEntryModel.id,
                )
                .where(*conditions)
                .group_by(JournalEntryModel.id)
                .order_by(
                    JournalEntryModel.entry_date.desc(),
                    JournalEntryModel.created_at.desc(),
                    JournalEntryModel.id.asc(),
                )
                .limit(page_size)
                .offset(offset)
            )
            rows = db.execute(stmt).mappings().all()
            branch_ids = [e["branch_id"] for e in rows if e["branch_id"] is not None]
            branches_by_id = get_branches_by_ids(ctx, branch_ids, conn=conn) if branch_ids else {}
            items = [
                {
                    "id": str(e["id"]),
                    "branch_id": str(e["branch_id"]) if e["branch_id"] else None,
                    "branch_name": (
                        str(branches_by_id[e["branch_id"]]["name"])
                        if e["branch_id"] in branches_by_id
                        else None
                    ),
                    "entry_number": str(e["entry_number"]),
                    "reference_type": str(e["reference_type"]),
                    "description": str(e["description"]),
                    "entry_date": e["entry_date"].isoformat(),
                    "created_at": e["created_at"].isoformat(),
                    "total_debit_cents": int(e["total_debit_cents"]),
                    "total_credit_cents": int(e["total_credit_cents"]),
                }
                for e in rows
            ]
            return items, total_count

    def get_financial_statements(
        self,
        ctx: CompanyContext,
        branch_id: str | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
    ) -> dict[str, Any]:
        branch_uuid = _parse_uuid(branch_id, "branch_id") if branch_id else None
        conditions = _build_entry_conditions(branch_uuid, date_from, date_to)
        with company_read_only_session(ctx) as conn:
            rows = self._query_account_sums(conn, conditions)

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
        with company_read_only_session(ctx) as conn:
            models = (
                orm_session(conn)
                .scalars(
                    select(AccountingPeriodLockModel).order_by(
                        AccountingPeriodLockModel.period_month.desc()
                    )
                )
                .all()
            )
            return [
                {
                    "id": str(m.id),
                    "period_month": str(m.period_month),
                    "locked_by_email": str(m.locked_by_email),
                    "locked_at": m.locked_at.isoformat(),
                }
                for m in models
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
        lock_id = uuid4()
        try:
            with company_session(ctx) as conn:
                db = orm_session(conn)
                lock = AccountingPeriodLockModel(
                    id=lock_id,
                    company_id=ctx.company_id,
                    period_month=period_month,
                    locked_by_email=locked_by_email,
                )
                db.add(lock)
                db.flush()
                db.refresh(lock)
                audit_public.record_audit_event(
                    ctx=ctx,
                    actor_email=locked_by_email,
                    actor_role=actor_role,
                    action="accounting.period_lock",
                    resource_type="accounting_period_lock",
                    resource_id=period_month,
                    metadata={
                        "lock_id": str(lock.id),
                        "period_month": period_month,
                    },
                    branch_id=None,
                    conn=conn,
                )
                return {
                    "id": str(lock.id),
                    "period_month": str(lock.period_month),
                    "locked_by_email": str(lock.locked_by_email),
                    "locked_at": lock.locked_at.isoformat(),
                }
        except IntegrityError as exc:
            raise ConflictError(f"Accounting period '{period_month}' is already locked") from exc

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
            deleted_id = orm_session(conn).scalar(
                delete(AccountingPeriodLockModel)
                .where(AccountingPeriodLockModel.period_month == period_month)
                .returning(AccountingPeriodLockModel.id)
            )
            if deleted_id is None:
                raise NotFoundError(f"Accounting period lock '{period_month}' not found")
            audit_public.record_audit_event(
                ctx=ctx,
                actor_email=actor_email,
                actor_role=actor_role,
                action="accounting.period_unlock",
                resource_type="accounting_period_lock",
                resource_id=period_month,
                metadata={
                    "lock_id": str(deleted_id),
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

    def get_journal_entry_numbers_by_ids(
        self,
        ctx: CompanyContext,
        entry_ids: Iterable[UUID],
        *,
        conn: TransactionHandle | None = None,
    ) -> dict[UUID, str]:
        unique_ids = list(dict.fromkeys(entry_ids))
        if not unique_ids:
            return {}
        narrowed = narrow_connection(conn)
        cm = nullcontext(narrowed) if narrowed is not None else company_read_only_session(ctx)
        with cm as active_conn:
            if not table_exists(active_conn, ctx.schema_name, "journal_entries"):
                return {}
            rows = (
                orm_session(active_conn)
                .execute(
                    select(JournalEntryModel.id, JournalEntryModel.entry_number).where(
                        JournalEntryModel.id.in_(unique_ids)
                    )
                )
                .all()
            )
            return {row[0]: str(row[1]) for row in rows}

    def count_journal_entries(
        self,
        ctx: CompanyContext,
        *,
        conn: TransactionHandle | None = None,
    ) -> int:
        narrowed = narrow_connection(conn)
        cm = nullcontext(narrowed) if narrowed is not None else company_read_only_session(ctx)
        with cm as active_conn:
            if not table_exists(active_conn, ctx.schema_name, "journal_entries"):
                return 0
            return int(
                orm_session(active_conn).scalar(select(func.count()).select_from(JournalEntryModel))
                or 0
            )
