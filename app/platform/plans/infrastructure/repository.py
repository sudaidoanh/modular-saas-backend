from __future__ import annotations

from typing import Any

from sqlalchemy import Connection, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.platform.plans.infrastructure.models import ModuleCatalogModel, PlanModel
from app.shared_kernel.domain.constants import ModuleKey, PlanCode
from app.shared_kernel.domain.exceptions import ConflictError, NotFoundError, ValidationError
from app.shared_kernel.infrastructure.cache.cache_service import cache_service
from app.shared_kernel.infrastructure.db.orm import orm_session
from app.shared_kernel.infrastructure.db.session import control_read_session, control_session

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


def _serialize_plan(plan: PlanModel) -> dict[str, Any]:
    return {
        "code": str(plan.code),
        "name": str(plan.name),
        "monthly_price_cents": int(plan.monthly_price_cents),
        "commission_rate_bps": int(plan.commission_rate_bps),
        "max_branches": int(plan.max_branches),
        "module_discount_pct": int(plan.module_discount_pct),
        "default_modules": list(plan.default_modules or []),
        "included_modules": list(plan.included_modules or []),
        "description": str(plan.description or ""),
        "version_lock": int(plan.version_lock),
    }


def _serialize_module_catalog_item(item: ModuleCatalogModel) -> dict[str, Any]:
    return {
        "code": str(item.code),
        "name": str(item.name),
        "description": str(item.description or ""),
        "base_monthly_price_cents": int(item.base_monthly_price_cents),
        "depends_on": list(item.depends_on or []),
        "is_default_free": bool(item.is_default_free),
        "sort_order": int(item.sort_order),
    }


class SqlAlchemyPlanRepository:
    def seed_default_plans(self, *, conn: Connection | None = None) -> None:
        def _seed(active_conn: Connection) -> None:
            db = orm_session(active_conn)
            for plan in DEFAULT_PLANS:
                stmt = pg_insert(PlanModel).values(
                    code=plan["code"],
                    name=plan["name"],
                    monthly_price_cents=plan["monthly_price_cents"],
                    commission_rate_bps=plan["commission_rate_bps"],
                    max_branches=plan["max_branches"],
                    module_discount_pct=plan["module_discount_pct"],
                    default_modules=list(plan["default_modules"]),
                    included_modules=list(plan["included_modules"]),
                    description=plan["description"],
                )
                db.execute(
                    stmt.on_conflict_do_update(
                        index_elements=[PlanModel.code],
                        set_={
                            "name": stmt.excluded.name,
                            "monthly_price_cents": stmt.excluded.monthly_price_cents,
                            "max_branches": stmt.excluded.max_branches,
                            "module_discount_pct": stmt.excluded.module_discount_pct,
                            "default_modules": stmt.excluded.default_modules,
                            "included_modules": stmt.excluded.included_modules,
                            "description": stmt.excluded.description,
                        },
                    )
                )

        if conn is not None:
            _seed(conn)
            return
        with control_session() as session_conn:
            _seed(session_conn)

    def seed_default_modules(self, *, conn: Connection | None = None) -> None:
        def _seed(active_conn: Connection) -> None:
            db = orm_session(active_conn)
            for mod in DEFAULT_MODULE_CATALOG:
                stmt = pg_insert(ModuleCatalogModel).values(
                    code=mod["code"],
                    name=mod["name"],
                    description=mod["description"],
                    base_monthly_price_cents=mod["base_monthly_price_cents"],
                    depends_on=list(mod["depends_on"]),
                    is_default_free=bool(mod["is_default_free"]),
                    sort_order=int(mod["sort_order"]),
                )
                db.execute(
                    stmt.on_conflict_do_update(
                        index_elements=[ModuleCatalogModel.code],
                        set_={
                            "name": stmt.excluded.name,
                            "description": stmt.excluded.description,
                            "base_monthly_price_cents": stmt.excluded.base_monthly_price_cents,
                            "depends_on": stmt.excluded.depends_on,
                            "is_default_free": stmt.excluded.is_default_free,
                            "sort_order": stmt.excluded.sort_order,
                        },
                    )
                )

        if conn is not None:
            _seed(conn)
            return
        with control_session() as session_conn:
            _seed(session_conn)

    def list_plans(self, *, conn: Connection | None = None) -> list[dict[str, Any]]:
        def _query(active_conn: Connection) -> list[dict[str, Any]]:
            rows = (
                orm_session(active_conn)
                .scalars(select(PlanModel).order_by(PlanModel.monthly_price_cents.asc()))
                .all()
            )
            return [_serialize_plan(p) for p in rows]

        if conn is not None:
            return _query(conn)
        with control_read_session() as session_conn:
            return _query(session_conn)

    def get_plan(self, code: str, *, conn: Connection | None = None) -> dict[str, Any] | None:
        def _query(active_conn: Connection) -> dict[str, Any] | None:
            plan = orm_session(active_conn).scalar(select(PlanModel).where(PlanModel.code == code))
            return _serialize_plan(plan) if plan is not None else None

        if conn is not None:
            return _query(conn)
        with control_read_session() as session_conn:
            return _query(session_conn)

    def get_plans_map(self, *, conn: Connection | None = None) -> dict[str, dict[str, Any]]:
        return {str(p["code"]): p for p in self.list_plans(conn=conn)}

    def list_module_catalog(self, *, conn: Connection | None = None) -> list[dict[str, Any]]:
        def _query(active_conn: Connection) -> list[dict[str, Any]]:
            rows = (
                orm_session(active_conn)
                .scalars(
                    select(ModuleCatalogModel).order_by(
                        ModuleCatalogModel.sort_order.asc(),
                        ModuleCatalogModel.code.asc(),
                    )
                )
                .all()
            )
            return [_serialize_module_catalog_item(item) for item in rows]

        if conn is not None:
            return _query(conn)
        with control_read_session() as session_conn:
            return _query(session_conn)

    def get_module_catalog_item(
        self, code: str, *, conn: Connection | None = None
    ) -> dict[str, Any] | None:
        clean = code.strip().lower()

        def _query(active_conn: Connection) -> dict[str, Any] | None:
            item = orm_session(active_conn).scalar(
                select(ModuleCatalogModel).where(ModuleCatalogModel.code == clean)
            )
            return _serialize_module_catalog_item(item) if item is not None else None

        if conn is not None:
            return _query(conn)
        with control_read_session() as session_conn:
            return _query(session_conn)

    def get_module_catalog_map(
        self, *, conn: Connection | None = None
    ) -> dict[str, dict[str, Any]]:
        return {str(item["code"]): item for item in self.list_module_catalog(conn=conn)}

    def update_plan(self, plan_code: str, data: dict[str, Any]) -> dict[str, Any]:
        updates: dict[str, Any] = {}

        if "monthly_price_cents" in data and data["monthly_price_cents"] is not None:
            price = data["monthly_price_cents"]
            if isinstance(price, bool) or not isinstance(price, int) or price < 0:
                raise ValidationError("monthly_price_cents must be an integer >= 0")
            updates["monthly_price_cents"] = price

        if "max_branches" in data and data["max_branches"] is not None:
            max_branches = data["max_branches"]
            if (
                isinstance(max_branches, bool)
                or not isinstance(max_branches, int)
                or max_branches < 1
            ):
                raise ValidationError("max_branches must be an integer >= 1")
            updates["max_branches"] = max_branches

        if "module_discount_pct" in data and data["module_discount_pct"] is not None:
            discount_pct = data["module_discount_pct"]
            if (
                isinstance(discount_pct, bool)
                or not isinstance(discount_pct, int)
                or discount_pct < 0
                or discount_pct > 90
            ):
                raise ValidationError("module_discount_pct must be an integer between 0 and 90")
            updates["module_discount_pct"] = discount_pct

        if "description" in data and data["description"] is not None:
            description = data["description"]
            if not isinstance(description, str) or not description.strip():
                raise ValidationError("description must be a non-empty string")
            updates["description"] = description.strip()

        expected_version = data.get("version_lock")
        if not updates:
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

        updates["version_lock"] = PlanModel.version_lock + 1

        with control_session() as conn:
            db = orm_session(conn)
            stmt = update(PlanModel).where(PlanModel.code == plan_code)
            if expected_version is not None:
                stmt = stmt.where(PlanModel.version_lock == int(expected_version))
            updated = db.scalar(stmt.values(**updates).returning(PlanModel))
            if updated is None:
                cur_ver = db.scalar(
                    select(PlanModel.version_lock).where(PlanModel.code == plan_code)
                )
                if cur_ver is not None:
                    raise ConflictError(
                        f"Stale record version: expected v{expected_version}, "
                        f"current v{int(cur_ver)} — reload and retry"
                    )
                raise NotFoundError(f"Plan '{plan_code}' not found")

            if "module_discount_pct" in updates:
                from app.platform.companies.public import recalculate_module_prices_for_plan

                catalog_map = self.get_module_catalog_map(conn=conn)
                recalculate_module_prices_for_plan(
                    plan_code,
                    int(updated.module_discount_pct),
                    catalog_map,
                    conn=conn,
                )

            result = _serialize_plan(updated)

        cache_service.delete_pattern("company_ctx", "*")
        return result
