from __future__ import annotations

from collections.abc import Iterable
from datetime import date
from typing import Any, Protocol
from uuid import UUID

from app.shared_kernel.domain.ports import TransactionHandle
from app.shared_kernel.domain.value_objects import CompanyContext


class AccountingRepositoryPort(Protocol):
    def seed_chart_of_accounts(
        self, ctx: CompanyContext, *, conn: TransactionHandle | None = None
    ) -> None: ...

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
    ) -> dict[str, Any]: ...

    def get_trial_balance(
        self,
        ctx: CompanyContext,
        branch_id: str | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
    ) -> dict[str, Any]: ...

    def list_journals_paginated(
        self,
        ctx: CompanyContext,
        *,
        branch_id: str | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]: ...

    def get_financial_statements(
        self,
        ctx: CompanyContext,
        branch_id: str | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
    ) -> dict[str, Any]: ...

    def list_period_locks(self, ctx: CompanyContext) -> list[dict[str, Any]]: ...

    def create_period_lock(
        self,
        ctx: CompanyContext,
        period_month: str,
        locked_by_email: str,
        actor_role: str = "",
    ) -> dict[str, Any]: ...

    def delete_period_lock(
        self,
        ctx: CompanyContext,
        period_month: str,
        actor_email: str = "system",
        actor_role: str = "",
    ) -> None: ...

    def get_journal_entry_numbers_by_ids(
        self,
        ctx: CompanyContext,
        entry_ids: Iterable[UUID],
        *,
        conn: TransactionHandle | None = None,
    ) -> dict[UUID, str]: ...

    def count_journal_entries(
        self,
        ctx: CompanyContext,
        *,
        conn: TransactionHandle | None = None,
    ) -> int: ...
