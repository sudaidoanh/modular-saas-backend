from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime
from typing import Any, Protocol
from uuid import UUID

from app.shared_kernel.domain.constants import PlanCode
from app.shared_kernel.domain.ports import TransactionHandle
from app.shared_kernel.domain.rules import DEFAULT_RETENTION_DAYS
from app.shared_kernel.domain.value_objects import CompanyContext


class CompanyRepositoryPort(Protocol):
    def get_active_company_by_slug(
        self, slug: str, *, conn: TransactionHandle | None = None
    ) -> CompanyContext: ...

    def get_company_by_id(
        self, company_id: UUID, *, conn: TransactionHandle | None = None
    ) -> dict[str, Any] | None: ...

    def get_companies_by_ids(
        self,
        company_ids: Sequence[UUID],
        *,
        active_only: bool = False,
        conn: TransactionHandle | None = None,
    ) -> dict[UUID, dict[str, Any]]: ...

    def list_companies(self, *, conn: TransactionHandle | None = None) -> list[dict[str, Any]]: ...

    def list_companies_paginated(
        self,
        *,
        q: str | None = None,
        status: str | None = None,
        plan_code: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]: ...

    def create_company_with_schema(
        self,
        slug: str,
        name: str,
        industry: str,
        owner_email: str,
        plan_code: str = PlanCode.ENTERPRISE.value,
    ) -> CompanyContext: ...

    def switch_subscription_plan(self, company_id: UUID, plan_code: str) -> dict[str, Any]: ...

    def recalculate_module_prices_for_plan(
        self,
        plan_code: str,
        new_discount_pct: int,
        catalog_map: dict[str, dict[str, Any]],
        *,
        conn: TransactionHandle | None = None,
    ) -> int: ...

    def get_company_subscription_details(
        self, company_id: UUID, *, conn: TransactionHandle | None = None
    ) -> dict[str, Any]: ...

    def get_subscription_snapshot(
        self, company_id: UUID, *, conn: TransactionHandle | None = None
    ) -> dict[str, Any]: ...

    def list_company_module_subscriptions(
        self,
        company_id: UUID,
        *,
        status: str | None = None,
        conn: TransactionHandle | None = None,
    ) -> list[dict[str, Any]]: ...

    def list_company_module_catalog(self, ctx: CompanyContext) -> list[dict[str, Any]]: ...

    def list_retention_notices(self, company_id: UUID) -> list[dict[str, Any]]: ...

    def subscribe_module(self, ctx: CompanyContext, module_code: str) -> dict[str, Any]: ...

    def cancel_module(
        self,
        ctx: CompanyContext,
        module_code: str,
        retention_days: int = DEFAULT_RETENTION_DAYS,
    ) -> dict[str, Any]: ...

    def restore_module(self, ctx: CompanyContext, module_code: str) -> dict[str, Any]: ...

    def cancel_plan(
        self,
        ctx: CompanyContext,
        retention_days: int = DEFAULT_RETENTION_DAYS,
    ) -> dict[str, Any]: ...

    def restore_plan(self, ctx: CompanyContext) -> dict[str, Any]: ...

    def update_company_status(
        self,
        company_id: UUID,
        status: str,
        expected_version: int | None = None,
    ) -> dict[str, Any]: ...

    def list_due_anniversary_subscriptions(
        self, as_of: datetime, *, conn: TransactionHandle | None = None
    ) -> list[dict[str, Any]]: ...

    def advance_subscription_billing_cycle(
        self,
        company_id: UUID,
        *,
        next_billing_at: datetime,
        current_period_start: date,
        current_period_end: date,
        conn: TransactionHandle | None = None,
    ) -> None: ...

    def list_pending_module_warnings(
        self,
        as_of: datetime,
        warning_cutoff: datetime,
        *,
        conn: TransactionHandle | None = None,
    ) -> list[dict[str, Any]]: ...

    def mark_module_warning_sent(
        self,
        module_sub_id: UUID,
        sent_at: datetime,
        *,
        conn: TransactionHandle | None = None,
    ) -> None: ...

    def list_expired_module_purges(
        self, as_of: datetime, *, conn: TransactionHandle | None = None
    ) -> list[dict[str, Any]]: ...

    def lock_and_verify_module_purge(
        self,
        company_id: UUID,
        module_sub_id: UUID,
        as_of: datetime,
        *,
        conn: TransactionHandle,
    ) -> bool: ...

    def mark_module_purged(
        self,
        company_id: UUID,
        module_sub_id: UUID,
        *,
        conn: TransactionHandle | None = None,
    ) -> list[str]: ...

    def list_pending_company_warnings(
        self,
        as_of: datetime,
        warning_cutoff: datetime,
        *,
        conn: TransactionHandle | None = None,
    ) -> list[dict[str, Any]]: ...

    def mark_company_warning_sent(
        self,
        sub_id: UUID,
        sent_at: datetime,
        *,
        conn: TransactionHandle | None = None,
    ) -> None: ...

    def list_expired_company_purges(
        self, as_of: datetime, *, conn: TransactionHandle | None = None
    ) -> list[dict[str, Any]]: ...

    def lock_and_verify_company_purge(
        self,
        sub_id: UUID,
        as_of: datetime,
        *,
        conn: TransactionHandle,
    ) -> bool: ...

    def mark_company_purged(
        self,
        company_id: UUID,
        sub_id: UUID,
        *,
        conn: TransactionHandle | None = None,
    ) -> None: ...

    def count_subscriptions_by_plan(
        self,
        *,
        active_only: bool = True,
        conn: TransactionHandle | None = None,
    ) -> dict[str, int]: ...

    def count_active_module_subscriptions_map(
        self, *, conn: TransactionHandle | None = None
    ) -> dict[str, int]: ...
