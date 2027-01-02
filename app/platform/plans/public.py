from __future__ import annotations

from typing import Any

from app.platform.plans.domain.ports import PlanRepositoryPort
from app.platform.plans.domain.rules import (
    calculate_plan_bundle_total_cents,
    calculate_plan_module_price,
)
from app.shared_kernel.domain.ports import TransactionHandle


def _plan_repo() -> PlanRepositoryPort:
    from app.platform.plans.wiring import get_plan_repository_port

    return get_plan_repository_port()


def seed_default_plans() -> None:
    _plan_repo().seed_default_plans()


def seed_default_modules() -> None:
    _plan_repo().seed_default_modules()


def get_plan(code: str, *, conn: TransactionHandle | None = None) -> dict[str, Any] | None:
    return _plan_repo().get_plan(code, conn=conn)


def list_plans(*, conn: TransactionHandle | None = None) -> list[dict[str, Any]]:
    return _plan_repo().list_plans(conn=conn)


def get_plans_map(*, conn: TransactionHandle | None = None) -> dict[str, dict[str, Any]]:
    return _plan_repo().get_plans_map(conn=conn)


def get_module_catalog_item(
    code: str, *, conn: TransactionHandle | None = None
) -> dict[str, Any] | None:
    return _plan_repo().get_module_catalog_item(code, conn=conn)


def get_module_catalog_map(*, conn: TransactionHandle | None = None) -> dict[str, dict[str, Any]]:
    return _plan_repo().get_module_catalog_map(conn=conn)


def list_module_catalog(*, conn: TransactionHandle | None = None) -> list[dict[str, Any]]:
    return _plan_repo().list_module_catalog(conn=conn)


def update_plan(plan_code: str, data: dict[str, Any]) -> dict[str, Any]:
    return _plan_repo().update_plan(plan_code, data)


def calculate_discounted_module_price(
    base_price_cents: int,
    discount_pct: int,
    is_default_free: bool = False,
) -> int:
    return calculate_plan_module_price(base_price_cents, discount_pct, is_default_free)


__all__ = [
    "calculate_discounted_module_price",
    "calculate_plan_bundle_total_cents",
    "get_module_catalog_item",
    "get_module_catalog_map",
    "get_plan",
    "get_plans_map",
    "list_module_catalog",
    "list_plans",
    "seed_default_modules",
    "seed_default_plans",
    "update_plan",
]
