from __future__ import annotations

import json
from typing import Any

from sqlalchemy import text

from app.shared_kernel.domain.constants import ModuleKey, PlanCode
from app.shared_kernel.domain.exceptions import ConflictError, NotFoundError, ValidationError
from app.shared_kernel.infrastructure.db.session import control_session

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
        with control_session() as conn:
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
                        "max_branches, included_modules, description, version_lock "
                        "FROM public.plans ORDER BY monthly_price_cents ASC"
                    )
                )
                .mappings()
                .all()
            )
            return [{**dict(r), "version_lock": int(r["version_lock"])} for r in rows]

    def get_plan(self, code: str) -> dict[str, Any] | None:
        with control_session() as conn:
            row = (
                conn.execute(
                    text(
                        "SELECT code, name, monthly_price_cents, commission_rate_bps, "
                        "max_branches, included_modules, description, version_lock "
                        "FROM public.plans WHERE code = :code"
                    ),
                    {"code": code},
                )
                .mappings()
                .first()
            )
            return {**dict(row), "version_lock": int(row["version_lock"])} if row else None

    def update_plan(self, plan_code: str, data: dict[str, Any]) -> dict[str, Any]:
        set_clauses: list[str] = []
        params: dict[str, Any] = {"code": plan_code}

        if "monthly_price_cents" in data and data["monthly_price_cents"] is not None:
            price = data["monthly_price_cents"]
            if isinstance(price, bool) or not isinstance(price, int) or price < 0:
                raise ValidationError("monthly_price_cents must be an integer >= 0")
            set_clauses.append("monthly_price_cents = :monthly_price_cents")
            params["monthly_price_cents"] = price

        if "max_branches" in data and data["max_branches"] is not None:
            max_branches = data["max_branches"]
            if (
                isinstance(max_branches, bool)
                or not isinstance(max_branches, int)
                or max_branches < 1
            ):
                raise ValidationError("max_branches must be an integer >= 1")
            set_clauses.append("max_branches = :max_branches")
            params["max_branches"] = max_branches

        if "description" in data and data["description"] is not None:
            description = data["description"]
            if not isinstance(description, str) or not description.strip():
                raise ValidationError("description must be a non-empty string")
            set_clauses.append("description = :description")
            params["description"] = description.strip()

        expected_version = data.get("version_lock")
        if not set_clauses:
            existing = self.get_plan(plan_code)
            if not existing:
                raise NotFoundError(f"Plan '{plan_code}' not found")
            if expected_version is not None and int(existing["version_lock"]) != int(
                expected_version
            ):
                raise ConflictError(
                    f"Stale record version: expected v{expected_version}, "
                    f"current v{int(existing['version_lock'])} — reload and retry"
                )
            return existing

        set_clauses.append("version_lock = version_lock + 1")
        where_sql = "WHERE code = :code"
        if expected_version is not None:
            where_sql += " AND version_lock = :expected_version"
            params["expected_version"] = int(expected_version)

        with control_session() as conn:
            row = (
                conn.execute(
                    text(
                        f"UPDATE public.plans SET {', '.join(set_clauses)} "
                        f"{where_sql} "
                        "RETURNING code, name, monthly_price_cents, commission_rate_bps, "
                        "max_branches, included_modules, description, version_lock"
                    ),
                    params,
                )
                .mappings()
                .first()
            )
            if not row:
                cur = (
                    conn.execute(
                        text("SELECT version_lock FROM public.plans WHERE code = :code"),
                        {"code": plan_code},
                    )
                    .mappings()
                    .first()
                )
                if cur:
                    raise ConflictError(
                        f"Stale record version: expected v{expected_version}, "
                        f"current v{int(cur['version_lock'])} — reload and retry"
                    )
                raise NotFoundError(f"Plan '{plan_code}' not found")
            return {**dict(row), "version_lock": int(row["version_lock"])}
