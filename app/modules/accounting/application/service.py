from __future__ import annotations

from datetime import date
from typing import Any
from uuid import UUID, uuid4

from app.modules.accounting.domain.entities import BalancedJournalDraft
from app.modules.accounting.domain.ports import AccountingRepositoryPort
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext


class AccountingApplicationService:
    def __init__(self, accounting: AccountingRepositoryPort) -> None:
        self._accounting = accounting

    def get_trial_balance(
        self,
        ctx: CompanyContext,
        *,
        branch_id: str | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
    ) -> dict[str, Any]:
        return self._accounting.get_trial_balance(
            ctx,
            branch_id=branch_id,
            date_from=date_from,
            date_to=date_to,
        )

    def get_financial_statements(
        self,
        ctx: CompanyContext,
        *,
        branch_id: str | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
    ) -> dict[str, Any]:
        return self._accounting.get_financial_statements(
            ctx,
            branch_id=branch_id,
            date_from=date_from,
            date_to=date_to,
        )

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
        return self._accounting.list_journals_paginated(
            ctx,
            branch_id=branch_id,
            date_from=date_from,
            date_to=date_to,
            page=page,
            page_size=page_size,
        )

    def create_manual_journal(
        self,
        ctx: CompanyContext,
        *,
        branch_id: UUID | None,
        description: str,
        lines: list[tuple[str, int, int, str]],
        entry_date: date | None = None,
    ) -> dict[str, Any]:
        draft = BalancedJournalDraft.from_tuples(
            description=description,
            lines=lines,
            entry_date=entry_date,
        )
        return self._accounting.post_balanced_journal(
            ctx=ctx,
            branch_id=branch_id,
            reference_type="manual_adjustment",
            reference_id=uuid4(),
            description=draft.description,
            lines=draft.to_tuples(),
            entry_date=draft.entry_date,
        )

    def list_period_locks(self, ctx: CompanyContext) -> list[dict[str, Any]]:
        return self._accounting.list_period_locks(ctx)

    def create_period_lock(
        self,
        ctx: CompanyContext,
        *,
        period_month: str,
        principal: AuthPrincipal,
    ) -> dict[str, Any]:
        role = principal.role_for_company(ctx.slug)
        return self._accounting.create_period_lock(
            ctx,
            period_month=period_month,
            locked_by_email=principal.email,
            actor_role=role.value if role else "",
        )

    def delete_period_lock(
        self,
        ctx: CompanyContext,
        *,
        period_month: str,
        principal: AuthPrincipal,
    ) -> None:
        role = principal.role_for_company(ctx.slug)
        self._accounting.delete_period_lock(
            ctx,
            period_month=period_month,
            actor_email=principal.email,
            actor_role=role.value if role else "",
        )
