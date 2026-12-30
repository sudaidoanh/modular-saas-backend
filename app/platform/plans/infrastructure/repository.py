from __future__ import annotations

import json
from typing import Any

from sqlalchemy import text

from app.shared_kernel.domain.constants import ModuleKey, PlanCode
from app.shared_kernel.domain.exceptions import ConflictError, NotFoundError, ValidationError
from app.shared_kernel.domain.rules import calculate_discounted_module_price
from app.shared_kernel.infrastructure.db.session import control_session

DEFAULT_PLANS: tuple[dict[str, Any], ...] = (
    {
        "code": PlanCode.STARTER.value,
        "name": "Starter",
        "monthly_price_cents": 2900,
        "commission_rate_bps": 100,
        "max_branches": 3,
        "module_discount_pct": 0,
        "default_modules": [ModuleKey.BLOG.value],
        "included_modules": [ModuleKey.BLOG.value],
        "description": (
            "Core workspace + free Blog CMS for up to 3 branches "
            "(0% add-on module discount, 1% GMV fee)."
        ),
    },
    {
        "code": PlanCode.GROWTH.value,
        "name": "Growth",
        "monthly_price_cents": 9900,
        "commission_rate_bps": 100,
        "max_branches": 10,
        "module_discount_pct": 15,
        "default_modules": [ModuleKey.BLOG.value],
        "included_modules": [ModuleKey.BLOG.value],
        "description": (
            "Core workspace + free Blog CMS for up to 10 branches "
            "(15% off all add-on modules, 1% GMV fee)."
        ),
    },
    {
        "code": PlanCode.ENTERPRISE.value,
        "name": "Enterprise",
        "monthly_price_cents": 24900,
        "commission_rate_bps": 100,
        "max_branches": 50,
        "module_discount_pct": 30,
        "default_modules": [ModuleKey.BLOG.value],
        "included_modules": [ModuleKey.BLOG.value],
        "description": (
            "Core workspace + free Blog CMS for up to 50 branches "
            "(30% off all add-on modules, 1% GMV fee)."
        ),
    },
)

DEFAULT_MODULE_CATALOG: tuple[dict[str, Any], ...] = (
    {
        "code": ModuleKey.BLOG.value,
        "name": "Blog & Editorial CMS",
        "description": "SEO-ready bilingual blog posts and editorial storefront publishing.",
        "base_monthly_price_cents": 0,
        "depends_on": [],
        "is_default_free": True,
        "sort_order": 1,
    },
    {
        "code": ModuleKey.COMMERCE.value,
        "name": "Multi-Branch Commerce",
        "description": "Product catalog, categories, storefront orders, refunds & 1% GMV billing.",
        "base_monthly_price_cents": 4900,
        "depends_on": [],
        "is_default_free": False,
        "sort_order": 2,
    },
    {
        "code": ModuleKey.INVENTORY.value,
        "name": "Multi-Branch Inventory",
        "description": "Per-branch stock levels and deadlock-safe inter-branch stock transfers.",
        "base_monthly_price_cents": 2900,
        "depends_on": [ModuleKey.COMMERCE.value],
        "is_default_free": False,
        "sort_order": 3,
    },
    {
        "code": ModuleKey.ACCOUNTING.value,
        "name": "Double-Entry Accounting",
        "description": "Chart of Accounts, automated debit/credit journals, trial balance & locks.",
        "base_monthly_price_cents": 3900,
        "depends_on": [],
        "is_default_free": False,
        "sort_order": 4,
    },
    {
        "code": ModuleKey.HRM.value,
        "name": "HRM & Payroll",
        "description": "Employee directory, branch staffing & monthly payroll runs.",
        "base_monthly_price_cents": 3500,
        "depends_on": [],
        "is_default_free": False,
        "sort_order": 5,
    },
    {
        "code": ModuleKey.LOOKUP.value,
        "name": "Paid Authenticity Lookup",
        "description": "Verified serial/certificate registry with per-query unlock payments.",
        "base_monthly_price_cents": 2500,
        "depends_on": [],
        "is_default_free": False,
        "sort_order": 6,
    },
    {
        "code": ModuleKey.ASYNC_JOBS.value,
        "name": "Async Cloud Jobs",
        "description": "Bulk CSV product imports, order exports & DLQ replay via cloud queues.",
        "base_monthly_price_cents": 1900,
        "depends_on": [],
        "is_default_free": False,
        "sort_order": 7,
    },
)


class SqlAlchemyPlanRepository:
    def seed_default_plans(self) -> None:
        with control_session() as conn:
            for plan in DEFAULT_PLANS:
                conn.execute(
                    text(
                        "INSERT INTO public.plans (code, name, monthly_price_cents, "
                        "commission_rate_bps, max_branches, module_discount_pct, "
                        "default_modules, included_modules, description) "
                        "VALUES (:code, :name, :price, :bps, :max_b, :disc, "
                        "CAST(:def_mods AS jsonb), CAST(:mods AS jsonb), :desc) "
                        "ON CONFLICT (code) DO UPDATE SET "
                        "name = EXCLUDED.name, "
                        "monthly_price_cents = EXCLUDED.monthly_price_cents, "
                        "max_branches = EXCLUDED.max_branches, "
                        "module_discount_pct = EXCLUDED.module_discount_pct, "
                        "default_modules = EXCLUDED.default_modules, "
                        "included_modules = EXCLUDED.included_modules, "
                        "description = EXCLUDED.description"
                    ),
                    {
                        "code": plan["code"],
                        "name": plan["name"],
                        "price": plan["monthly_price_cents"],
                        "bps": plan["commission_rate_bps"],
                        "max_b": plan["max_branches"],
                        "disc": plan["module_discount_pct"],
                        "def_mods": json.dumps(plan["default_modules"]),
                        "mods": json.dumps(plan["included_modules"]),
                        "desc": plan["description"],
                    },
                )

    def seed_default_modules(self) -> None:
        with control_session() as conn:
            for mod in DEFAULT_MODULE_CATALOG:
                conn.execute(
                    text(
                        "INSERT INTO public.module_catalog "
                        "(code, name, description, base_monthly_price_cents, depends_on, "
                        "is_default_free, sort_order) "
                        "VALUES (:code, :name, :desc, :price, CAST(:deps AS jsonb), "
                        ":is_free, :sort_ord) "
                        "ON CONFLICT (code) DO UPDATE SET "
                        "name = EXCLUDED.name, "
                        "description = EXCLUDED.description, "
                        "base_monthly_price_cents = EXCLUDED.base_monthly_price_cents, "
                        "depends_on = EXCLUDED.depends_on, "
                        "is_default_free = EXCLUDED.is_default_free, "
                        "sort_order = EXCLUDED.sort_order"
                    ),
                    {
                        "code": mod["code"],
                        "name": mod["name"],
                        "desc": mod["description"],
                        "price": mod["base_monthly_price_cents"],
                        "deps": json.dumps(mod["depends_on"]),
                        "is_free": mod["is_default_free"],
                        "sort_ord": mod["sort_order"],
                    },
                )

    def list_plans(self) -> list[dict[str, Any]]:
        with control_session() as conn:
            rows = (
                conn.execute(
                    text(
                        "SELECT code, name, monthly_price_cents, commission_rate_bps, "
                        "max_branches, module_discount_pct, default_modules, included_modules, "
                        "description, version_lock "
                        "FROM public.plans ORDER BY monthly_price_cents ASC"
                    )
                )
                .mappings()
                .all()
            )
            return [
                {
                    **dict(r),
                    "module_discount_pct": int(r["module_discount_pct"]),
                    "default_modules": list(r["default_modules"] or []),
                    "included_modules": list(r["included_modules"] or []),
                    "version_lock": int(r["version_lock"]),
                }
                for r in rows
            ]

    def get_plan(self, code: str) -> dict[str, Any] | None:
        with control_session() as conn:
            row = (
                conn.execute(
                    text(
                        "SELECT code, name, monthly_price_cents, commission_rate_bps, "
                        "max_branches, module_discount_pct, default_modules, included_modules, "
                        "description, version_lock "
                        "FROM public.plans WHERE code = :code"
                    ),
                    {"code": code},
                )
                .mappings()
                .first()
            )
            if not row:
                return None
            return {
                **dict(row),
                "module_discount_pct": int(row["module_discount_pct"]),
                "default_modules": list(row["default_modules"] or []),
                "included_modules": list(row["included_modules"] or []),
                "version_lock": int(row["version_lock"]),
            }

    def list_module_catalog(self) -> list[dict[str, Any]]:
        with control_session() as conn:
            rows = (
                conn.execute(
                    text(
                        "SELECT code, name, description, base_monthly_price_cents, depends_on, "
                        "is_default_free, sort_order "
                        "FROM public.module_catalog ORDER BY sort_order ASC, code ASC"
                    )
                )
                .mappings()
                .all()
            )
            return [
                {
                    "code": str(r["code"]),
                    "name": str(r["name"]),
                    "description": str(r["description"]),
                    "base_monthly_price_cents": int(r["base_monthly_price_cents"]),
                    "depends_on": list(r["depends_on"] or []),
                    "is_default_free": bool(r["is_default_free"]),
                    "sort_order": int(r["sort_order"]),
                }
                for r in rows
            ]

    def get_module_catalog_item(self, code: str) -> dict[str, Any] | None:
        with control_session() as conn:
            row = (
                conn.execute(
                    text(
                        "SELECT code, name, description, base_monthly_price_cents, depends_on, "
                        "is_default_free, sort_order "
                        "FROM public.module_catalog WHERE code = :code"
                    ),
                    {"code": code.strip().lower()},
                )
                .mappings()
                .first()
            )
            if not row:
                return None
            return {
                "code": str(row["code"]),
                "name": str(row["name"]),
                "description": str(row["description"]),
                "base_monthly_price_cents": int(row["base_monthly_price_cents"]),
                "depends_on": list(row["depends_on"] or []),
                "is_default_free": bool(row["is_default_free"]),
                "sort_order": int(row["sort_order"]),
            }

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

        if "module_discount_pct" in data and data["module_discount_pct"] is not None:
            discount_pct = data["module_discount_pct"]
            if (
                isinstance(discount_pct, bool)
                or not isinstance(discount_pct, int)
                or discount_pct < 0
                or discount_pct > 90
            ):
                raise ValidationError("module_discount_pct must be an integer between 0 and 90")
            set_clauses.append("module_discount_pct = :module_discount_pct")
            params["module_discount_pct"] = discount_pct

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
                        "max_branches, module_discount_pct, default_modules, included_modules, "
                        "description, version_lock"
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

            if "module_discount_pct" in params:
                new_discount_pct = int(row["module_discount_pct"])
                active_mod_rows = (
                    conn.execute(
                        text(
                            "SELECT cms.id, mc.base_monthly_price_cents, mc.is_default_free "
                            "FROM public.company_module_subscriptions cms "
                            "JOIN public.company_subscriptions cs "
                            "  ON cs.company_id = cms.company_id "
                            "JOIN public.module_catalog mc "
                            "  ON mc.code = cms.module_code "
                            "WHERE cs.plan_code = :pcode AND cms.status = 'active'"
                        ),
                        {"pcode": plan_code},
                    )
                    .mappings()
                    .all()
                )
                for mod in active_mod_rows:
                    new_price = (
                        0
                        if bool(mod["is_default_free"])
                        else calculate_discounted_module_price(
                            int(mod["base_monthly_price_cents"]), new_discount_pct
                        )
                    )
                    conn.execute(
                        text(
                            "UPDATE public.company_module_subscriptions "
                            "SET effective_price_cents = :price, "
                            "version_lock = version_lock + 1 "
                            "WHERE id = :id"
                        ),
                        {"price": new_price, "id": mod["id"]},
                    )

            return {
                **dict(row),
                "module_discount_pct": int(row["module_discount_pct"]),
                "default_modules": list(row["default_modules"] or []),
                "included_modules": list(row["included_modules"] or []),
                "version_lock": int(row["version_lock"]),
            }
