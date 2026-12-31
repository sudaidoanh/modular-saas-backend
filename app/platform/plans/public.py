from __future__ import annotations

from typing import Any

from sqlalchemy import Connection

from app.platform.plans.infrastructure.repository import SqlAlchemyPlanRepository
from app.shared_kernel.domain.rules import (
    calculate_discounted_module_price as _calc_discounted_price,
)


def seed_default_plans() -> None:
    SqlAlchemyPlanRepository().seed_default_plans()


def seed_default_modules() -> None:
    SqlAlchemyPlanRepository().seed_default_modules()


def get_plan(code: str, *, conn: Connection | None = None) -> dict[str, Any] | None:
    return SqlAlchemyPlanRepository().get_plan(code, conn=conn)


def list_plans(*, conn: Connection | None = None) -> list[dict[str, Any]]:
    return SqlAlchemyPlanRepository().list_plans(conn=conn)


def get_plans_map(*, conn: Connection | None = None) -> dict[str, dict[str, Any]]:
    return SqlAlchemyPlanRepository().get_plans_map(conn=conn)


def get_module_catalog_item(code: str, *, conn: Connection | None = None) -> dict[str, Any] | None:
    return SqlAlchemyPlanRepository().get_module_catalog_item(code, conn=conn)


def get_module_catalog_map(*, conn: Connection | None = None) -> dict[str, dict[str, Any]]:
    return SqlAlchemyPlanRepository().get_module_catalog_map(conn=conn)


def list_module_catalog(*, conn: Connection | None = None) -> list[dict[str, Any]]:
    return SqlAlchemyPlanRepository().list_module_catalog(conn=conn)


def update_plan(plan_code: str, data: dict[str, Any]) -> dict[str, Any]:
    return SqlAlchemyPlanRepository().update_plan(plan_code, data)


def calculate_discounted_module_price(
    base_price_cents: int,
    discount_pct: int,
    is_default_free: bool = False,
) -> int:
    if is_default_free:
        return 0
    return _calc_discounted_price(base_price_cents, discount_pct)
