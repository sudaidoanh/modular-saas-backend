from __future__ import annotations

import json
from typing import Any

from sqlalchemy import text

from app.shared_kernel.domain.constants import ModuleKey, PlanCode
from app.shared_kernel.infrastructure.db.session import admin_transaction, control_session

DEFAULT_PLANS: tuple[dict[str, Any], ...] = (
    {
        "code": PlanCode.STARTER.value,
        "name": "Starter",
        "monthly_price_cents": 2900,
        "commission_rate_bps": 100,
        "max_branches": 2,
        "included_modules": [ModuleKey.COMMERCE.value, ModuleKey.BLOG.value],
        "description": "Commerce storefront + Blog CMS for up to 2 branches (1% GMV fee).",
    },
    {
        "code": PlanCode.GROWTH.value,
        "name": "Growth",
        "monthly_price_cents": 9900,
        "commission_rate_bps": 100,
        "max_branches": 10,
        "included_modules": [
            ModuleKey.COMMERCE.value,
            ModuleKey.ACCOUNTING.value,
            ModuleKey.LOOKUP.value,
            ModuleKey.BLOG.value,
            ModuleKey.ASYNC_JOBS.value,
        ],
        "description": (
            "Commerce + Accounting Ledger + Paid Lookup + Blog + Async Jobs (10 branches)."
        ),
    },
    {
        "code": PlanCode.ENTERPRISE.value,
        "name": "Enterprise",
        "monthly_price_cents": 24900,
        "commission_rate_bps": 100,
        "max_branches": 100,
        "included_modules": [m.value for m in ModuleKey],
        "description": (
            "Full interlocking suite: Commerce, Accounting, HRM, Paid Lookup, Blog, Floci Jobs."
        ),
    },
)


class SqlAlchemyPlanRepository:
    def seed_default_plans(self) -> None:
        with admin_transaction() as conn:
            for plan in DEFAULT_PLANS:
                conn.execute(
                    text(
                        "INSERT INTO public.plans (code, name, monthly_price_cents, "
                        "commission_rate_bps, max_branches, included_modules, description) "
                        "VALUES (:code, :name, :price, :bps, :max_b, CAST(:mods AS jsonb), :desc) "
                        "ON CONFLICT (code) DO UPDATE SET "
                        "name = EXCLUDED.name, monthly_price_cents = EXCLUDED.monthly_price_cents, "
                        "max_branches = EXCLUDED.max_branches, "
                        "included_modules = EXCLUDED.included_modules, "
                        "description = EXCLUDED.description"
                    ),
                    {
                        "code": plan["code"],
                        "name": plan["name"],
                        "price": plan["monthly_price_cents"],
                        "bps": plan["commission_rate_bps"],
                        "max_b": plan["max_branches"],
                        "mods": json.dumps(plan["included_modules"]),
                        "desc": plan["description"],
                    },
                )

    def list_plans(self) -> list[dict[str, Any]]:
        with control_session() as conn:
            rows = (
                conn.execute(
                    text(
                        "SELECT code, name, monthly_price_cents, commission_rate_bps, "
                        "max_branches, included_modules, description "
                        "FROM public.plans ORDER BY monthly_price_cents ASC"
                    )
                )
                .mappings()
                .all()
            )
            return [dict(r) for r in rows]

    def get_plan(self, code: str) -> dict[str, Any] | None:
        with control_session() as conn:
            row = (
                conn.execute(
                    text(
                        "SELECT code, name, monthly_price_cents, commission_rate_bps, "
                        "max_branches, included_modules, description "
                        "FROM public.plans WHERE code = :code"
                    ),
                    {"code": code},
                )
                .mappings()
                .first()
            )
            return dict(row) if row else None
