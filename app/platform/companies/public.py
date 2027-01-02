from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime
from typing import Any
from uuid import UUID

from app.platform.companies.domain.ports import CompanyRepositoryPort
from app.shared_kernel.domain.constants import PlanCode
from app.shared_kernel.domain.exceptions import NotFoundError
from app.shared_kernel.domain.ports import TransactionHandle
from app.shared_kernel.domain.rules import DEFAULT_RETENTION_DAYS
from app.shared_kernel.domain.value_objects import CompanyContext


def _company_repo() -> CompanyRepositoryPort:
    from app.platform.companies.wiring import get_company_repository_port

    return get_company_repository_port()


def get_company_by_slug(
    slug: str, *, conn: TransactionHandle | None = None
) -> CompanyContext | None:
    try:
        return _company_repo().get_active_company_by_slug(slug, conn=conn)
    except NotFoundError:
        return None


resolve_company_context = get_company_by_slug


def get_company_by_id(
    company_id: UUID,
    *,
    conn: TransactionHandle | None = None,
) -> dict[str, Any] | None:
    return _company_repo().get_company_by_id(company_id, conn=conn)


def get_companies_by_ids(
    company_ids: Sequence[UUID],
    *,
    active_only: bool = False,
    conn: TransactionHandle | None = None,
) -> dict[UUID, dict[str, Any]]:
    return _company_repo().get_companies_by_ids(
        company_ids,
        active_only=active_only,
        conn=conn,
    )


def list_active_companies(*, conn: TransactionHandle | None = None) -> list[dict[str, Any]]:
    return [
        company
        for company in _company_repo().list_companies(conn=conn)
        if str(company.get("status", "")) == "active"
    ]


def list_companies_with_subscriptions(
    *, conn: TransactionHandle | None = None
) -> list[dict[str, Any]]:
    return _company_repo().list_companies(conn=conn)


def list_companies_paginated(
    *,
    q: str | None = None,
    status: str | None = None,
    plan_code: str | None = None,
    page: int = 1,
    page_size: int = 50,
) -> tuple[list[dict[str, Any]], int]:
    return _company_repo().list_companies_paginated(
        q=q,
        status=status,
        plan_code=plan_code,
        page=page,
        page_size=page_size,
    )


def get_company_subscription_details(
    company_id: UUID,
    *,
    conn: TransactionHandle | None = None,
) -> dict[str, Any]:
    return _company_repo().get_company_subscription_details(company_id, conn=conn)


def get_subscription_snapshot(
    company_id: UUID,
    *,
    conn: TransactionHandle | None = None,
) -> dict[str, Any]:
    return _company_repo().get_subscription_snapshot(company_id, conn=conn)


def list_company_module_subscriptions(
    company_id: UUID,
    *,
    status: str | None = None,
    conn: TransactionHandle | None = None,
) -> list[dict[str, Any]]:
    return _company_repo().list_company_module_subscriptions(
        company_id,
        status=status,
        conn=conn,
    )


def list_company_module_catalog(ctx: CompanyContext) -> list[dict[str, Any]]:
    return _company_repo().list_company_module_catalog(ctx)


def list_retention_notices(company_id: UUID) -> list[dict[str, Any]]:
    return _company_repo().list_retention_notices(company_id)


def list_due_anniversary_subscriptions(
    as_of: datetime,
    *,
    conn: TransactionHandle | None = None,
) -> list[dict[str, Any]]:
    return _company_repo().list_due_anniversary_subscriptions(as_of, conn=conn)


def advance_subscription_billing_cycle(
    company_id: UUID,
    *,
    next_billing_at: datetime,
    current_period_start: date,
    current_period_end: date,
    conn: TransactionHandle | None = None,
) -> None:
    _company_repo().advance_subscription_billing_cycle(
        company_id,
        next_billing_at=next_billing_at,
        current_period_start=current_period_start,
        current_period_end=current_period_end,
        conn=conn,
    )


def list_pending_module_warnings(
    as_of: datetime,
    warning_cutoff: datetime,
    *,
    conn: TransactionHandle | None = None,
) -> list[dict[str, Any]]:
    return _company_repo().list_pending_module_warnings(as_of, warning_cutoff, conn=conn)


def mark_module_warning_sent(
    module_sub_id: UUID,
    sent_at: datetime,
    *,
    conn: TransactionHandle | None = None,
) -> None:
    _company_repo().mark_module_warning_sent(module_sub_id, sent_at, conn=conn)


def list_expired_module_purges(
    as_of: datetime,
    *,
    conn: TransactionHandle | None = None,
) -> list[dict[str, Any]]:
    return _company_repo().list_expired_module_purges(as_of, conn=conn)


def lock_and_verify_module_purge(
    company_id: UUID,
    module_sub_id: UUID,
    as_of: datetime,
    *,
    conn: TransactionHandle,
) -> bool:
    return _company_repo().lock_and_verify_module_purge(company_id, module_sub_id, as_of, conn=conn)


def mark_module_purged(
    company_id: UUID,
    module_sub_id: UUID,
    *,
    conn: TransactionHandle | None = None,
) -> list[str]:
    return _company_repo().mark_module_purged(company_id, module_sub_id, conn=conn)


def list_pending_company_warnings(
    as_of: datetime,
    warning_cutoff: datetime,
    *,
    conn: TransactionHandle | None = None,
) -> list[dict[str, Any]]:
    return _company_repo().list_pending_company_warnings(as_of, warning_cutoff, conn=conn)


def mark_company_warning_sent(
    sub_id: UUID,
    sent_at: datetime,
    *,
    conn: TransactionHandle | None = None,
) -> None:
    _company_repo().mark_company_warning_sent(sub_id, sent_at, conn=conn)


def list_expired_company_purges(
    as_of: datetime,
    *,
    conn: TransactionHandle | None = None,
) -> list[dict[str, Any]]:
    return _company_repo().list_expired_company_purges(as_of, conn=conn)


def lock_and_verify_company_purge(
    sub_id: UUID,
    as_of: datetime,
    *,
    conn: TransactionHandle,
) -> bool:
    return _company_repo().lock_and_verify_company_purge(sub_id, as_of, conn=conn)


def mark_company_purged(
    company_id: UUID,
    sub_id: UUID,
    *,
    conn: TransactionHandle | None = None,
) -> None:
    _company_repo().mark_company_purged(company_id, sub_id, conn=conn)


def count_subscriptions_by_plan(
    *,
    active_only: bool = True,
    conn: TransactionHandle | None = None,
) -> dict[str, int]:
    return _company_repo().count_subscriptions_by_plan(active_only=active_only, conn=conn)


def count_active_module_subscriptions_map(
    *,
    conn: TransactionHandle | None = None,
) -> dict[str, int]:
    return _company_repo().count_active_module_subscriptions_map(conn=conn)


def create_company_with_schema(
    slug: str,
    name: str,
    industry: str,
    owner_email: str,
    plan_code: str = PlanCode.ENTERPRISE.value,
) -> CompanyContext:
    return _company_repo().create_company_with_schema(
        slug=slug,
        name=name,
        industry=industry,
        owner_email=owner_email,
        plan_code=plan_code,
    )


def update_company_status(
    company_id: UUID,
    status: str,
    expected_version: int | None = None,
) -> dict[str, Any]:
    return _company_repo().update_company_status(
        company_id,
        status,
        expected_version=expected_version,
    )


def update_subscription(company_id: UUID, plan_code: str) -> dict[str, Any]:
    return _company_repo().switch_subscription_plan(company_id, plan_code)


switch_subscription_plan = update_subscription


def recalculate_module_prices_for_plan(
    plan_code: str,
    new_discount_pct: int,
    catalog_map: dict[str, dict[str, Any]],
    *,
    conn: TransactionHandle | None = None,
) -> int:
    return _company_repo().recalculate_module_prices_for_plan(
        plan_code,
        new_discount_pct,
        catalog_map,
        conn=conn,
    )


def subscribe_module(ctx: CompanyContext, module_code: str) -> dict[str, Any]:
    return _company_repo().subscribe_module(ctx, module_code)


def cancel_module(
    ctx: CompanyContext,
    module_code: str,
    retention_days: int = DEFAULT_RETENTION_DAYS,
) -> dict[str, Any]:
    return _company_repo().cancel_module(
        ctx,
        module_code,
        retention_days=retention_days,
    )


def restore_module(ctx: CompanyContext, module_code: str) -> dict[str, Any]:
    return _company_repo().restore_module(ctx, module_code)


def cancel_company_subscription(
    ctx: CompanyContext,
    retention_days: int = DEFAULT_RETENTION_DAYS,
) -> dict[str, Any]:
    return _company_repo().cancel_plan(ctx, retention_days=retention_days)


def restore_company_subscription(ctx: CompanyContext) -> dict[str, Any]:
    return _company_repo().restore_plan(ctx)
