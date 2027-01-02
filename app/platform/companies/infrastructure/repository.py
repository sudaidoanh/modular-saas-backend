from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Connection, and_, func, insert, not_, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.modules.accounting.public import ensure_default_chart_of_accounts
from app.platform.companies.infrastructure.models import (
    CompanyModel,
    CompanyModuleSubscriptionModel,
    CompanySubscriptionModel,
)
from app.platform.plans.public import (
    calculate_discounted_module_price,
    get_module_catalog_item,
    get_module_catalog_map,
    get_plan,
    get_plans_map,
    list_module_catalog,
)
from app.shared_kernel.domain.constants import DB_OWNER_ROLE, ModuleKey, PlanCode
from app.shared_kernel.domain.exceptions import ConflictError, NotFoundError, ValidationError
from app.shared_kernel.domain.ports import TransactionHandle
from app.shared_kernel.domain.rules import (
    DEFAULT_RETENTION_DAYS,
    add_calendar_months,
    days_remaining_until,
)
from app.shared_kernel.domain.value_objects import CompanyContext, schema_name_for_company
from app.shared_kernel.infrastructure.cache.cache_service import (
    cache_service,
    invalidate_after_commit,
)
from app.shared_kernel.infrastructure.config import get_settings
from app.shared_kernel.infrastructure.db.alembic_runner import (
    upgrade_company_core,
    upgrade_company_module,
)
from app.shared_kernel.infrastructure.db.migrations import (
    record_company_migrations,
    record_company_module_migration,
)
from app.shared_kernel.infrastructure.db.orm import orm_session
from app.shared_kernel.infrastructure.db.session import (
    control_read_session,
    control_session,
    narrow_connection,
    owner_transaction,
)


def _sync_enabled_modules(conn: Connection, company_id: UUID) -> list[str]:
    db = orm_session(conn)
    active_rows = db.scalars(
        select(CompanyModuleSubscriptionModel.module_code)
        .where(
            CompanyModuleSubscriptionModel.company_id == company_id,
            CompanyModuleSubscriptionModel.status == "active",
        )
        .order_by(CompanyModuleSubscriptionModel.module_code.asc())
    ).all()
    enabled = [str(code) for code in active_rows]
    db.execute(
        update(CompanySubscriptionModel)
        .where(CompanySubscriptionModel.company_id == company_id)
        .values(enabled_modules=enabled, updated_at=func.now())
    )
    return enabled


def _serialize_company_with_subscription(
    company: CompanyModel,
    sub: CompanySubscriptionModel,
    plan: dict[str, Any] | None,
) -> dict[str, Any]:
    return {
        "id": str(company.id),
        "slug": str(company.slug),
        "name": str(company.name),
        "industry": str(company.industry),
        "schema_name": str(company.schema_name),
        "owner_email": str(company.owner_email),
        "status": str(company.status),
        "version_lock": int(company.version_lock),
        "created_at": company.created_at.isoformat(),
        "plan_code": str(sub.plan_code),
        "enabled_modules": list(sub.enabled_modules or []),
        "monthly_price_cents": int(plan["monthly_price_cents"]) if plan else 0,
        "max_branches": int(plan["max_branches"]) if plan else 1,
        "module_discount_pct": int(plan["module_discount_pct"]) if plan else 0,
    }


def _serialize_company_brief(company: CompanyModel) -> dict[str, Any]:
    return {
        "id": str(company.id),
        "slug": str(company.slug),
        "name": str(company.name),
        "industry": str(company.industry),
        "schema_name": str(company.schema_name),
        "owner_email": str(company.owner_email),
        "status": str(company.status),
    }


def _serialize_company_context(ctx: CompanyContext) -> dict[str, Any]:
    return {
        "company_id": str(ctx.company_id),
        "slug": ctx.slug,
        "name": ctx.name,
        "industry": ctx.industry,
        "schema_name": ctx.schema_name,
        "plan_code": ctx.plan_code,
        "max_branches": ctx.max_branches,
        "enabled_modules": sorted(m.value for m in ctx.enabled_modules),
        "owner_email": ctx.owner_email,
    }


def _deserialize_company_context(data: Any) -> CompanyContext | None:
    if not isinstance(data, dict):
        return None
    try:
        return CompanyContext(
            company_id=UUID(str(data["company_id"])),
            slug=str(data["slug"]),
            name=str(data["name"]),
            industry=str(data["industry"]),
            schema_name=str(data["schema_name"]),
            plan_code=str(data["plan_code"]),
            max_branches=int(data["max_branches"]),
            enabled_modules=frozenset(
                ModuleKey(str(m)) for m in (data.get("enabled_modules") or [])
            ),
            owner_email=str(data["owner_email"]),
        )
    except (KeyError, TypeError, ValueError):
        return None


def _invalidate_company_caches(
    slug: str | None,
    company_id: UUID | None = None,
    *,
    invalidate_principals: bool = False,
    conn: Connection | None = None,
) -> None:
    if slug:
        invalidate_after_commit(conn, delete=("company_ctx", slug.strip().lower()))
    if company_id is not None:
        invalidate_after_commit(conn, delete_pattern=("public_portal", f"{company_id}:*"))
    if invalidate_principals:
        invalidate_after_commit(conn, delete_pattern=("principal", "*"))


class SqlAlchemyCompanyRepository:
    def get_active_company_by_slug(
        self, slug: str, *, conn: TransactionHandle | None = None
    ) -> CompanyContext:
        sa_conn = narrow_connection(conn)
        cache_key = slug.strip().lower()

        def _query(active_conn: Connection) -> CompanyContext:
            row = (
                orm_session(active_conn)
                .execute(
                    select(CompanyModel, CompanySubscriptionModel)
                    .join(
                        CompanySubscriptionModel,
                        CompanySubscriptionModel.company_id == CompanyModel.id,
                    )
                    .where(CompanyModel.slug == slug, CompanyModel.status == "active")
                )
                .first()
            )
            if row is None:
                raise NotFoundError(f"Company '{slug}' not found")
            company, sub = row
            plan = get_plan(str(sub.plan_code), conn=active_conn)
            if plan is None:
                raise NotFoundError(f"Company '{slug}' plan '{sub.plan_code}' not found")
            modules = frozenset(ModuleKey(m) for m in (sub.enabled_modules or []))
            return CompanyContext(
                company_id=company.id,
                slug=str(company.slug),
                name=str(company.name),
                industry=str(company.industry),
                schema_name=str(company.schema_name),
                plan_code=str(sub.plan_code),
                max_branches=int(plan["max_branches"]),
                enabled_modules=modules,
                owner_email=str(company.owner_email),
            )

        if sa_conn is not None:
            return _query(sa_conn)
        cached = _deserialize_company_context(cache_service.get_json("company_ctx", cache_key))
        if cached is not None:
            return cached
        with control_read_session() as session_conn:
            ctx = _query(session_conn)
        cache_service.set_json(
            "company_ctx",
            cache_key,
            _serialize_company_context(ctx),
            ttl_seconds=get_settings().cache_ttl_company_seconds,
        )
        return ctx

    def get_company_by_id(
        self,
        company_id: UUID,
        *,
        conn: TransactionHandle | None = None,
    ) -> dict[str, Any] | None:
        sa_conn = narrow_connection(conn)

        def _query(active_conn: Connection) -> dict[str, Any] | None:
            company = orm_session(active_conn).scalar(
                select(CompanyModel).where(CompanyModel.id == company_id)
            )
            return _serialize_company_brief(company) if company is not None else None

        if sa_conn is not None:
            return _query(sa_conn)
        with control_read_session() as session_conn:
            return _query(session_conn)

    def get_companies_by_ids(
        self,
        company_ids: Sequence[UUID],
        *,
        active_only: bool = False,
        conn: TransactionHandle | None = None,
    ) -> dict[UUID, dict[str, Any]]:
        sa_conn = narrow_connection(conn)
        unique_ids = list(dict.fromkeys(company_ids))
        if not unique_ids:
            return {}

        def _query(active_conn: Connection) -> dict[UUID, dict[str, Any]]:
            stmt = select(CompanyModel).where(CompanyModel.id.in_(unique_ids))
            if active_only:
                stmt = stmt.where(CompanyModel.status == "active")
            rows = orm_session(active_conn).scalars(stmt).all()
            return {c.id: _serialize_company_brief(c) for c in rows}

        if sa_conn is not None:
            return _query(sa_conn)
        with control_read_session() as session_conn:
            return _query(session_conn)

    def list_companies(self, *, conn: TransactionHandle | None = None) -> list[dict[str, Any]]:
        sa_conn = narrow_connection(conn)

        def _query(active_conn: Connection) -> list[dict[str, Any]]:
            rows = (
                orm_session(active_conn)
                .execute(
                    select(CompanyModel, CompanySubscriptionModel)
                    .join(
                        CompanySubscriptionModel,
                        CompanySubscriptionModel.company_id == CompanyModel.id,
                    )
                    .where(CompanyModel.status != "purged")
                    .order_by(CompanyModel.created_at.asc())
                )
                .all()
            )
            plans_map = get_plans_map(conn=active_conn)
            return [
                _serialize_company_with_subscription(c, s, plans_map.get(str(s.plan_code)))
                for c, s in rows
            ]

        if sa_conn is not None:
            return _query(sa_conn)
        with control_read_session() as session_conn:
            return _query(session_conn)

    def list_companies_paginated(
        self,
        *,
        q: str | None = None,
        status: str | None = None,
        plan_code: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        conditions: list[Any] = []
        clean_status = status.strip().lower() if status else ""
        if clean_status:
            conditions.append(CompanyModel.status == clean_status)
        else:
            conditions.append(CompanyModel.status != "purged")

        clean_plan = plan_code.strip().lower() if plan_code else ""
        if clean_plan:
            conditions.append(CompanySubscriptionModel.plan_code == clean_plan)

        clean_q = q.strip() if q else ""
        if clean_q:
            pattern = f"%{clean_q}%"
            conditions.append(
                or_(
                    CompanyModel.name.ilike(pattern),
                    CompanyModel.slug.ilike(pattern),
                    CompanyModel.owner_email.ilike(pattern),
                )
            )

        offset = (page - 1) * page_size
        with control_read_session() as conn:
            db = orm_session(conn)
            total_count = int(
                db.scalar(
                    select(func.count())
                    .select_from(CompanyModel)
                    .join(
                        CompanySubscriptionModel,
                        CompanySubscriptionModel.company_id == CompanyModel.id,
                    )
                    .where(*conditions)
                )
                or 0
            )
            rows = db.execute(
                select(CompanyModel, CompanySubscriptionModel)
                .join(
                    CompanySubscriptionModel,
                    CompanySubscriptionModel.company_id == CompanyModel.id,
                )
                .where(*conditions)
                .order_by(CompanyModel.created_at.asc(), CompanyModel.id.asc())
                .limit(page_size)
                .offset(offset)
            ).all()
            plans_map = get_plans_map(conn=conn)
            items = [
                _serialize_company_with_subscription(c, s, plans_map.get(str(s.plan_code)))
                for c, s in rows
            ]
            return items, total_count

    def create_company_with_schema(
        self,
        slug: str,
        name: str,
        industry: str,
        owner_email: str,
        plan_code: str = PlanCode.ENTERPRISE.value,
    ) -> CompanyContext:
        clean_slug = slug.strip().lower()
        try:
            schema_name = schema_name_for_company(clean_slug)
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc

        plan = get_plan(plan_code)
        if not plan:
            raise ValidationError(f"Unknown subscription plan '{plan_code}'")

        company_id = uuid4()
        default_modules = list(plan.get("default_modules") or [ModuleKey.BLOG.value])
        now = datetime.now(UTC)
        anchor_day = now.day
        next_billing_at = add_calendar_months(now, 1, anchor_day=anchor_day)

        with owner_transaction() as conn:
            db = orm_session(conn)
            exists = db.scalar(select(CompanyModel.id).where(CompanyModel.slug == clean_slug))
            if exists is not None:
                raise ConflictError(f"Company slug '{clean_slug}' already exists")

            db.execute(
                insert(CompanyModel).values(
                    id=company_id,
                    slug=clean_slug,
                    name=name.strip(),
                    industry=industry.strip().lower(),
                    schema_name=schema_name,
                    owner_email=owner_email.strip().lower(),
                    status="active",
                )
            )
            db.execute(
                insert(CompanySubscriptionModel).values(
                    id=uuid4(),
                    company_id=company_id,
                    plan_code=plan_code,
                    enabled_modules=default_modules,
                    status="active",
                    current_period_start=now.date(),
                    current_period_end=(now + timedelta(days=30)).date(),
                    registered_at=now,
                    billing_anchor_day=anchor_day,
                    next_billing_at=next_billing_at,
                )
            )

            upgrade_company_core(conn, schema_name)
            record_company_migrations(conn, schema_name)

            for mod_code in default_modules:
                mk = ModuleKey(mod_code)
                upgrade_company_module(conn, schema_name, mk)
                record_company_module_migration(conn, schema_name, mk)
                db.execute(
                    pg_insert(CompanyModuleSubscriptionModel)
                    .values(
                        id=uuid4(),
                        company_id=company_id,
                        module_code=mk.value,
                        status="active",
                        effective_price_cents=0,
                        subscribed_at=now,
                        migrated_at=now,
                    )
                    .on_conflict_do_nothing(
                        index_elements=[
                            CompanyModuleSubscriptionModel.company_id,
                            CompanyModuleSubscriptionModel.module_code,
                        ]
                    )
                )

        _invalidate_company_caches(clean_slug, company_id)
        return CompanyContext(
            company_id=company_id,
            slug=clean_slug,
            name=name.strip(),
            industry=industry.strip().lower(),
            schema_name=schema_name,
            plan_code=plan_code,
            max_branches=int(plan["max_branches"]),
            enabled_modules=frozenset(ModuleKey(m) for m in default_modules),
            owner_email=owner_email.strip().lower(),
        )

    def switch_subscription_plan(self, company_id: UUID, plan_code: str) -> dict[str, Any]:
        plan = get_plan(plan_code)
        if not plan:
            raise ValidationError(f"Unknown subscription plan '{plan_code}'")
        discount_pct = int(plan["module_discount_pct"])

        company_slug: str | None = None
        with control_session() as conn:
            db = orm_session(conn)
            raw_slug = db.scalar(select(CompanyModel.slug).where(CompanyModel.id == company_id))
            company_slug = str(raw_slug) if raw_slug is not None else None
            db.execute(
                update(CompanySubscriptionModel)
                .where(CompanySubscriptionModel.company_id == company_id)
                .values(
                    plan_code=plan_code,
                    status="active",
                    cancelled_at=None,
                    purge_after=None,
                    warning_email_sent_at=None,
                    updated_at=func.now(),
                )
            )
            catalog_map = get_module_catalog_map(conn=conn)
            active_mods = db.scalars(
                select(CompanyModuleSubscriptionModel).where(
                    CompanyModuleSubscriptionModel.company_id == company_id,
                    CompanyModuleSubscriptionModel.status == "active",
                )
            ).all()
            for mod in active_mods:
                cat_item = catalog_map.get(str(mod.module_code))
                if cat_item is None:
                    continue
                new_price = calculate_discounted_module_price(
                    int(cat_item["base_monthly_price_cents"]),
                    discount_pct,
                    bool(cat_item["is_default_free"]),
                )
                db.execute(
                    update(CompanyModuleSubscriptionModel)
                    .where(CompanyModuleSubscriptionModel.id == mod.id)
                    .values(
                        effective_price_cents=new_price,
                        version_lock=CompanyModuleSubscriptionModel.version_lock + 1,
                    )
                )
        _invalidate_company_caches(company_slug, company_id)
        return plan

    def recalculate_module_prices_for_plan(
        self,
        plan_code: str,
        new_discount_pct: int,
        catalog_map: dict[str, dict[str, Any]],
        *,
        conn: TransactionHandle | None = None,
    ) -> int:
        sa_conn = narrow_connection(conn)

        def _recalc(active_conn: Connection) -> int:
            db = orm_session(active_conn)
            rows = db.scalars(
                select(CompanyModuleSubscriptionModel)
                .join(
                    CompanySubscriptionModel,
                    CompanySubscriptionModel.company_id
                    == CompanyModuleSubscriptionModel.company_id,
                )
                .where(
                    CompanySubscriptionModel.plan_code == plan_code,
                    CompanyModuleSubscriptionModel.status == "active",
                )
            ).all()
            updated_count = 0
            for mod in rows:
                cat_item = catalog_map.get(str(mod.module_code))
                if cat_item is None:
                    continue
                new_price = calculate_discounted_module_price(
                    int(cat_item["base_monthly_price_cents"]),
                    new_discount_pct,
                    bool(cat_item["is_default_free"]),
                )
                db.execute(
                    update(CompanyModuleSubscriptionModel)
                    .where(CompanyModuleSubscriptionModel.id == mod.id)
                    .values(
                        effective_price_cents=new_price,
                        version_lock=CompanyModuleSubscriptionModel.version_lock + 1,
                    )
                )
                updated_count += 1
            return updated_count

        if sa_conn is not None:
            return _recalc(sa_conn)
        with control_session() as session_conn:
            return _recalc(session_conn)

    def get_company_subscription_details(
        self, company_id: UUID, *, conn: TransactionHandle | None = None
    ) -> dict[str, Any]:
        sa_conn = narrow_connection(conn)

        def _query(active_conn: Connection) -> dict[str, Any]:
            sub = orm_session(active_conn).scalar(
                select(CompanySubscriptionModel).where(
                    CompanySubscriptionModel.company_id == company_id
                )
            )
            if sub is None:
                raise NotFoundError(f"Subscription for company '{company_id}' not found")
            plan = get_plan(str(sub.plan_code), conn=active_conn)
            if plan is None:
                raise NotFoundError(f"Plan '{sub.plan_code}' not found")
            purge_after = sub.purge_after
            return {
                "plan_code": str(sub.plan_code),
                "plan_name": str(plan["name"]),
                "plan_status": str(sub.status),
                "monthly_price_cents": int(plan["monthly_price_cents"]),
                "max_branches": int(plan["max_branches"]),
                "module_discount_pct": int(plan["module_discount_pct"]),
                "registered_at": sub.registered_at.isoformat() if sub.registered_at else None,
                "billing_anchor_day": int(sub.billing_anchor_day),
                "next_billing_at": sub.next_billing_at.isoformat() if sub.next_billing_at else None,
                "plan_cancelled_at": sub.cancelled_at.isoformat() if sub.cancelled_at else None,
                "plan_purge_after": purge_after.isoformat() if purge_after else None,
                "plan_days_remaining": (
                    days_remaining_until(purge_after)
                    if purge_after and str(sub.status) == "pending_deletion"
                    else None
                ),
                "plan_warning_email_sent": sub.warning_email_sent_at is not None,
            }

        if sa_conn is not None:
            return _query(sa_conn)
        with control_read_session() as session_conn:
            return _query(session_conn)

    def get_subscription_snapshot(
        self, company_id: UUID, *, conn: TransactionHandle | None = None
    ) -> dict[str, Any]:
        sa_conn = narrow_connection(conn)

        def _query(active_conn: Connection) -> dict[str, Any]:
            details = self.get_company_subscription_details(company_id, conn=active_conn)
            active_mods = self.list_company_module_subscriptions(
                company_id, status="active", conn=active_conn
            )
            return {
                **details,
                "active_modules": active_mods,
            }

        if sa_conn is not None:
            return _query(sa_conn)
        with control_read_session() as session_conn:
            return _query(session_conn)

    def list_company_module_subscriptions(
        self,
        company_id: UUID,
        *,
        status: str | None = None,
        conn: TransactionHandle | None = None,
    ) -> list[dict[str, Any]]:
        sa_conn = narrow_connection(conn)

        def _query(active_conn: Connection) -> list[dict[str, Any]]:
            stmt = select(CompanyModuleSubscriptionModel).where(
                CompanyModuleSubscriptionModel.company_id == company_id
            )
            if status is not None:
                stmt = stmt.where(CompanyModuleSubscriptionModel.status == status)
            rows = orm_session(active_conn).scalars(stmt).all()
            catalog_map = get_module_catalog_map(conn=active_conn)
            enriched: list[dict[str, Any]] = [
                {
                    "id": str(r.id),
                    "company_id": str(r.company_id),
                    "module_code": str(r.module_code),
                    "module_name": str(
                        catalog_map.get(str(r.module_code), {}).get("name", r.module_code)
                    ),
                    "sort_order": int(
                        catalog_map.get(str(r.module_code), {}).get("sort_order", 99)
                    ),
                    "status": str(r.status),
                    "effective_price_cents": int(r.effective_price_cents),
                    "subscribed_at": r.subscribed_at.isoformat() if r.subscribed_at else None,
                    "cancelled_at": r.cancelled_at.isoformat() if r.cancelled_at else None,
                    "purge_after": r.purge_after.isoformat() if r.purge_after else None,
                    "migrated_at": r.migrated_at.isoformat() if r.migrated_at else None,
                    "version_lock": int(r.version_lock),
                }
                for r in rows
            ]
            enriched.sort(key=lambda m: (int(m["sort_order"]), str(m["module_code"])))
            return enriched

        if sa_conn is not None:
            return _query(sa_conn)
        with control_read_session() as session_conn:
            return _query(session_conn)

    def list_company_module_catalog(self, ctx: CompanyContext) -> list[dict[str, Any]]:
        with control_read_session() as conn:
            db = orm_session(conn)
            sub = db.scalar(
                select(CompanySubscriptionModel).where(
                    CompanySubscriptionModel.company_id == ctx.company_id
                )
            )
            plan = get_plan(str(sub.plan_code), conn=conn) if sub is not None else None
            discount_pct = int(plan["module_discount_pct"]) if plan else 0
            catalog_items = list_module_catalog(conn=conn)
            sub_rows = db.scalars(
                select(CompanyModuleSubscriptionModel).where(
                    CompanyModuleSubscriptionModel.company_id == ctx.company_id
                )
            ).all()
            subs_by_code = {str(s.module_code): s for s in sub_rows}

        items: list[dict[str, Any]] = []
        for cat in catalog_items:
            code = str(cat["code"])
            base_price = int(cat["base_monthly_price_cents"])
            is_free = bool(cat["is_default_free"])
            computed_price = calculate_discounted_module_price(base_price, discount_pct, is_free)
            mod_sub = subs_by_code.get(code)
            sub_status = str(mod_sub.status) if mod_sub is not None else "not_subscribed"
            purge_after = mod_sub.purge_after if mod_sub is not None else None
            days_left = (
                days_remaining_until(purge_after)
                if sub_status == "pending_deletion" and purge_after is not None
                else None
            )
            items.append(
                {
                    "code": code,
                    "name": str(cat["name"]),
                    "description": str(cat["description"]),
                    "base_monthly_price_cents": base_price,
                    "effective_price_cents": computed_price,
                    "is_default_free": is_free,
                    "depends_on": list(cat["depends_on"] or []),
                    "sort_order": int(cat["sort_order"]),
                    "status": sub_status,
                    "subscribed_at": (
                        mod_sub.subscribed_at.isoformat()
                        if mod_sub is not None and mod_sub.subscribed_at
                        else None
                    ),
                    "cancelled_at": (
                        mod_sub.cancelled_at.isoformat()
                        if mod_sub is not None and mod_sub.cancelled_at
                        else None
                    ),
                    "purge_after": purge_after.isoformat() if purge_after else None,
                    "days_remaining": days_left,
                    "warning_email_sent": (
                        mod_sub.warning_email_sent_at is not None if mod_sub is not None else False
                    ),
                    "migrated_at": (
                        mod_sub.migrated_at.isoformat()
                        if mod_sub is not None and mod_sub.migrated_at
                        else None
                    ),
                }
            )
        return items

    def list_retention_notices(self, company_id: UUID) -> list[dict[str, Any]]:
        notices: list[dict[str, Any]] = []
        with control_read_session() as conn:
            db = orm_session(conn)
            plan_sub = db.scalar(
                select(CompanySubscriptionModel).where(
                    CompanySubscriptionModel.company_id == company_id,
                    CompanySubscriptionModel.status == "pending_deletion",
                    CompanySubscriptionModel.purge_after.is_not(None),
                )
            )
            if plan_sub is not None and plan_sub.purge_after is not None:
                plan = get_plan(str(plan_sub.plan_code), conn=conn)
                plan_name = str(plan["name"]) if plan else str(plan_sub.plan_code)
                notices.append(
                    {
                        "scope": "plan",
                        "target_code": str(plan_sub.plan_code),
                        "target_name": plan_name,
                        "status": "pending_deletion",
                        "cancelled_at": (
                            plan_sub.cancelled_at.isoformat() if plan_sub.cancelled_at else None
                        ),
                        "purge_after": plan_sub.purge_after.isoformat(),
                        "days_remaining": days_remaining_until(plan_sub.purge_after),
                        "warning_email_sent": plan_sub.warning_email_sent_at is not None,
                    }
                )

            mod_rows = db.scalars(
                select(CompanyModuleSubscriptionModel)
                .where(
                    CompanyModuleSubscriptionModel.company_id == company_id,
                    CompanyModuleSubscriptionModel.status == "pending_deletion",
                    CompanyModuleSubscriptionModel.purge_after.is_not(None),
                )
                .order_by(
                    CompanyModuleSubscriptionModel.purge_after.asc(),
                    CompanyModuleSubscriptionModel.module_code.asc(),
                )
            ).all()
            if mod_rows:
                catalog_map = get_module_catalog_map(conn=conn)
                for m in mod_rows:
                    if m.purge_after is None:
                        continue
                    mcode = str(m.module_code)
                    mname = str(catalog_map.get(mcode, {}).get("name", mcode))
                    notices.append(
                        {
                            "scope": "module",
                            "target_code": mcode,
                            "target_name": mname,
                            "status": "pending_deletion",
                            "cancelled_at": m.cancelled_at.isoformat() if m.cancelled_at else None,
                            "purge_after": m.purge_after.isoformat(),
                            "days_remaining": days_remaining_until(m.purge_after),
                            "warning_email_sent": m.warning_email_sent_at is not None,
                        }
                    )

        notices.sort(key=lambda n: str(n["purge_after"]))
        return notices

    def subscribe_module(self, ctx: CompanyContext, module_code: str) -> dict[str, Any]:
        clean_code = module_code.strip().lower()
        catalog_item = get_module_catalog_item(clean_code)
        if not catalog_item:
            raise NotFoundError(f"Module '{module_code}' not found in catalog")
        module_key = ModuleKey(clean_code)
        required_deps = list(catalog_item["depends_on"])
        now = datetime.now(UTC)

        with owner_transaction() as conn:
            db = orm_session(conn)
            sub = db.scalar(
                select(CompanySubscriptionModel)
                .where(CompanySubscriptionModel.company_id == ctx.company_id)
                .with_for_update()
            )
            if sub is None:
                raise NotFoundError(f"Subscription for company '{ctx.company_id}' not found")
            if str(sub.status) != "active":
                raise ConflictError(
                    "Cannot subscribe to modules while workspace plan is pending deletion"
                )
            plan = get_plan(str(sub.plan_code), conn=conn)
            discount_pct = int(plan["module_discount_pct"]) if plan else 0

            active_set = {
                str(code)
                for code in db.scalars(
                    select(CompanyModuleSubscriptionModel.module_code).where(
                        CompanyModuleSubscriptionModel.company_id == ctx.company_id,
                        CompanyModuleSubscriptionModel.status == "active",
                    )
                ).all()
            }
            missing_deps = [dep for dep in required_deps if dep not in active_set]
            if missing_deps:
                raise ConflictError(
                    f"Module '{clean_code}' requires active module(s): {', '.join(missing_deps)}"
                )

            effective_price = calculate_discounted_module_price(
                int(catalog_item["base_monthly_price_cents"]),
                discount_pct,
                bool(catalog_item["is_default_free"]),
            )

            upgrade_company_module(conn, ctx.schema_name, module_key)
            record_company_module_migration(conn, ctx.schema_name, module_key)

            upsert_stmt = pg_insert(CompanyModuleSubscriptionModel).values(
                id=uuid4(),
                company_id=ctx.company_id,
                module_code=clean_code,
                status="active",
                effective_price_cents=effective_price,
                subscribed_at=now,
                cancelled_at=None,
                purge_after=None,
                warning_email_sent_at=None,
                migrated_at=now,
            )
            db.execute(
                upsert_stmt.on_conflict_do_update(
                    index_elements=[
                        CompanyModuleSubscriptionModel.company_id,
                        CompanyModuleSubscriptionModel.module_code,
                    ],
                    set_={
                        "status": "active",
                        "effective_price_cents": upsert_stmt.excluded.effective_price_cents,
                        "cancelled_at": None,
                        "purge_after": None,
                        "warning_email_sent_at": None,
                        "migrated_at": upsert_stmt.excluded.migrated_at,
                        "version_lock": CompanyModuleSubscriptionModel.version_lock + 1,
                    },
                )
            )
            enabled_modules = _sync_enabled_modules(conn, ctx.company_id)

        _invalidate_company_caches(ctx.slug, ctx.company_id)

        if module_key == ModuleKey.ACCOUNTING:
            updated_ctx = replace(
                ctx, enabled_modules=frozenset(ModuleKey(m) for m in enabled_modules)
            )
            ensure_default_chart_of_accounts(updated_ctx)

        return {
            "module_code": clean_code,
            "name": catalog_item["name"],
            "status": "active",
            "effective_price_cents": effective_price,
            "migrated_at": now.isoformat(),
            "executed_by_role": DB_OWNER_ROLE,
            "enabled_modules": enabled_modules,
        }

    def cancel_module(
        self,
        ctx: CompanyContext,
        module_code: str,
        retention_days: int = DEFAULT_RETENTION_DAYS,
    ) -> dict[str, Any]:
        clean_code = module_code.strip().lower()
        catalog_item = get_module_catalog_item(clean_code)
        if not catalog_item:
            raise NotFoundError(f"Module '{module_code}' not found in catalog")

        now = datetime.now(UTC)
        purge_after = now + timedelta(days=retention_days)

        with control_session() as conn:
            db = orm_session(conn)
            db.scalar(
                select(CompanySubscriptionModel.id)
                .where(CompanySubscriptionModel.company_id == ctx.company_id)
                .with_for_update()
            )
            current = db.scalar(
                select(CompanyModuleSubscriptionModel)
                .where(
                    CompanyModuleSubscriptionModel.company_id == ctx.company_id,
                    CompanyModuleSubscriptionModel.module_code == clean_code,
                )
                .with_for_update()
            )
            if current is None or str(current.status) != "active":
                raise ValidationError(f"Module '{clean_code}' is not currently active")

            other_active_codes = [
                str(c)
                for c in db.scalars(
                    select(CompanyModuleSubscriptionModel.module_code).where(
                        CompanyModuleSubscriptionModel.company_id == ctx.company_id,
                        CompanyModuleSubscriptionModel.status == "active",
                        CompanyModuleSubscriptionModel.module_code != clean_code,
                    )
                ).all()
            ]
            catalog_map = get_module_catalog_map(conn=conn)
            active_dependents = [
                code
                for code in other_active_codes
                if clean_code in list(catalog_map.get(code, {}).get("depends_on") or [])
            ]
            if active_dependents:
                raise ConflictError(
                    f"Cannot cancel '{clean_code}' while dependent module(s) are active: "
                    f"{', '.join(sorted(active_dependents))}"
                )

            db.execute(
                update(CompanyModuleSubscriptionModel)
                .where(CompanyModuleSubscriptionModel.id == current.id)
                .values(
                    status="pending_deletion",
                    cancelled_at=now,
                    purge_after=purge_after,
                    warning_email_sent_at=None,
                    version_lock=CompanyModuleSubscriptionModel.version_lock + 1,
                )
            )
            enabled_modules = _sync_enabled_modules(conn, ctx.company_id)

        _invalidate_company_caches(ctx.slug, ctx.company_id)

        return {
            "module_code": clean_code,
            "name": catalog_item["name"],
            "status": "pending_deletion",
            "cancelled_at": now.isoformat(),
            "purge_after": purge_after.isoformat(),
            "days_remaining": days_remaining_until(purge_after, now),
            "enabled_modules": enabled_modules,
        }

    def restore_module(self, ctx: CompanyContext, module_code: str) -> dict[str, Any]:
        clean_code = module_code.strip().lower()
        catalog_item = get_module_catalog_item(clean_code)
        if not catalog_item:
            raise NotFoundError(f"Module '{module_code}' not found in catalog")
        required_deps = list(catalog_item["depends_on"])
        now = datetime.now(UTC)

        with control_session() as conn:
            db = orm_session(conn)
            sub = db.scalar(
                select(CompanySubscriptionModel)
                .where(CompanySubscriptionModel.company_id == ctx.company_id)
                .with_for_update()
            )
            current = db.scalar(
                select(CompanyModuleSubscriptionModel)
                .where(
                    CompanyModuleSubscriptionModel.company_id == ctx.company_id,
                    CompanyModuleSubscriptionModel.module_code == clean_code,
                )
                .with_for_update()
            )
            if current is None or str(current.status) != "pending_deletion":
                raise ValidationError(f"Module '{clean_code}' is not pending deletion")
            purge_after = current.purge_after
            if purge_after is None or purge_after <= now:
                raise ConflictError(f"Retention window for module '{clean_code}' has expired")

            active_set = {
                str(code)
                for code in db.scalars(
                    select(CompanyModuleSubscriptionModel.module_code).where(
                        CompanyModuleSubscriptionModel.company_id == ctx.company_id,
                        CompanyModuleSubscriptionModel.status == "active",
                    )
                ).all()
            }
            missing_deps = [dep for dep in required_deps if dep not in active_set]
            if missing_deps:
                raise ConflictError(
                    f"Module '{clean_code}' requires active module(s): {', '.join(missing_deps)}"
                )

            plan = get_plan(str(sub.plan_code), conn=conn) if sub is not None else None
            discount_pct = int(plan["module_discount_pct"]) if plan else 0
            effective_price = calculate_discounted_module_price(
                int(catalog_item["base_monthly_price_cents"]),
                discount_pct,
                bool(catalog_item["is_default_free"]),
            )

            db.execute(
                update(CompanyModuleSubscriptionModel)
                .where(CompanyModuleSubscriptionModel.id == current.id)
                .values(
                    status="active",
                    effective_price_cents=effective_price,
                    cancelled_at=None,
                    purge_after=None,
                    warning_email_sent_at=None,
                    version_lock=CompanyModuleSubscriptionModel.version_lock + 1,
                )
            )
            enabled_modules = _sync_enabled_modules(conn, ctx.company_id)

        _invalidate_company_caches(ctx.slug, ctx.company_id)

        return {
            "module_code": clean_code,
            "name": catalog_item["name"],
            "status": "active",
            "effective_price_cents": effective_price,
            "cancelled_at": None,
            "purge_after": None,
            "days_remaining": None,
            "enabled_modules": enabled_modules,
        }

    def cancel_plan(
        self,
        ctx: CompanyContext,
        retention_days: int = DEFAULT_RETENTION_DAYS,
    ) -> dict[str, Any]:
        now = datetime.now(UTC)
        purge_after = now + timedelta(days=retention_days)
        with control_session() as conn:
            db = orm_session(conn)
            current = db.scalar(
                select(CompanySubscriptionModel)
                .where(CompanySubscriptionModel.company_id == ctx.company_id)
                .with_for_update()
            )
            if current is None:
                raise NotFoundError("Company subscription not found")
            if str(current.status) == "pending_deletion":
                raise ValidationError("Subscription plan is already pending deletion")
            db.execute(
                update(CompanySubscriptionModel)
                .where(CompanySubscriptionModel.company_id == ctx.company_id)
                .values(
                    status="pending_deletion",
                    cancelled_at=now,
                    purge_after=purge_after,
                    warning_email_sent_at=None,
                    updated_at=func.now(),
                )
            )
        _invalidate_company_caches(ctx.slug, ctx.company_id)
        return {
            "plan_code": ctx.plan_code,
            "status": "pending_deletion",
            "cancelled_at": now.isoformat(),
            "purge_after": purge_after.isoformat(),
            "days_remaining": days_remaining_until(purge_after, now),
        }

    def restore_plan(self, ctx: CompanyContext) -> dict[str, Any]:
        now = datetime.now(UTC)
        with control_session() as conn:
            db = orm_session(conn)
            current = db.scalar(
                select(CompanySubscriptionModel)
                .where(CompanySubscriptionModel.company_id == ctx.company_id)
                .with_for_update()
            )
            if current is None or str(current.status) != "pending_deletion":
                raise ValidationError("Subscription plan is not pending deletion")
            purge_after = current.purge_after
            if purge_after is None or purge_after <= now:
                raise ConflictError("Subscription plan retention window has expired")
            db.execute(
                update(CompanySubscriptionModel)
                .where(CompanySubscriptionModel.company_id == ctx.company_id)
                .values(
                    status="active",
                    cancelled_at=None,
                    purge_after=None,
                    warning_email_sent_at=None,
                    updated_at=func.now(),
                )
            )
        _invalidate_company_caches(ctx.slug, ctx.company_id)
        return {
            "plan_code": ctx.plan_code,
            "status": "active",
            "cancelled_at": None,
            "purge_after": None,
            "days_remaining": None,
        }

    def update_company_status(
        self,
        company_id: UUID,
        status: str,
        expected_version: int | None = None,
    ) -> dict[str, Any]:
        if status not in {"active", "suspended"}:
            raise ValidationError(
                f"Invalid company status '{status}': expected 'active' or 'suspended'"
            )

        with control_session() as conn:
            db = orm_session(conn)
            stmt = update(CompanyModel).where(CompanyModel.id == company_id)
            if expected_version is not None:
                stmt = stmt.where(CompanyModel.version_lock == int(expected_version))
            updated = db.scalar(
                stmt.values(
                    status=status,
                    version_lock=CompanyModel.version_lock + 1,
                ).returning(CompanyModel)
            )
            if updated is None:
                cur_ver = db.scalar(
                    select(CompanyModel.version_lock).where(CompanyModel.id == company_id)
                )
                if cur_ver is not None:
                    raise ConflictError(
                        f"Stale record version: expected v{expected_version}, "
                        f"current v{int(cur_ver)} — reload and retry"
                    )
                raise NotFoundError(f"Company '{company_id}' not found")
            result = {
                "id": str(updated.id),
                "slug": str(updated.slug),
                "name": str(updated.name),
                "industry": str(updated.industry),
                "schema_name": str(updated.schema_name),
                "owner_email": str(updated.owner_email),
                "status": str(updated.status),
                "version_lock": int(updated.version_lock),
            }
        _invalidate_company_caches(
            str(result["slug"]),
            company_id,
            invalidate_principals=True,
        )
        return result

    # ── Gateway helpers for billing, anniversary & retention workers ──────

    def list_due_anniversary_subscriptions(
        self,
        as_of: datetime,
        *,
        conn: TransactionHandle | None = None,
    ) -> list[dict[str, Any]]:
        sa_conn = narrow_connection(conn)

        def _query(active_conn: Connection) -> list[dict[str, Any]]:
            rows = (
                orm_session(active_conn)
                .execute(
                    select(CompanyModel, CompanySubscriptionModel)
                    .join(
                        CompanySubscriptionModel,
                        CompanySubscriptionModel.company_id == CompanyModel.id,
                    )
                    .where(
                        CompanyModel.status == "active",
                        CompanySubscriptionModel.status == "active",
                        CompanySubscriptionModel.next_billing_at.is_not(None),
                        CompanySubscriptionModel.next_billing_at <= as_of,
                    )
                    .order_by(
                        CompanySubscriptionModel.next_billing_at.asc(),
                        CompanyModel.created_at.asc(),
                    )
                )
                .all()
            )
            plans_map = get_plans_map(conn=active_conn)
            result: list[dict[str, Any]] = []
            for comp, sub in rows:
                plan = plans_map.get(str(sub.plan_code))
                if plan is None:
                    continue
                result.append(
                    {
                        "id": comp.id,
                        "slug": str(comp.slug),
                        "name": str(comp.name),
                        "industry": str(comp.industry),
                        "schema_name": str(comp.schema_name),
                        "owner_email": str(comp.owner_email),
                        "plan_code": str(sub.plan_code),
                        "enabled_modules": list(sub.enabled_modules or []),
                        "billing_anchor_day": int(sub.billing_anchor_day),
                        "next_billing_at": sub.next_billing_at,
                        "plan_name": str(plan["name"]),
                        "monthly_price_cents": int(plan["monthly_price_cents"]),
                        "max_branches": int(plan["max_branches"]),
                        "commission_rate_bps": int(plan["commission_rate_bps"]),
                    }
                )
            return result

        if sa_conn is not None:
            return _query(sa_conn)
        with control_session() as session_conn:
            return _query(session_conn)

    def advance_subscription_billing_cycle(
        self,
        company_id: UUID,
        *,
        next_billing_at: datetime,
        current_period_start: date,
        current_period_end: date,
        conn: TransactionHandle | None = None,
    ) -> None:
        sa_conn = narrow_connection(conn)

        def _advance(active_conn: Connection) -> None:
            orm_session(active_conn).execute(
                update(CompanySubscriptionModel)
                .where(CompanySubscriptionModel.company_id == company_id)
                .values(
                    next_billing_at=next_billing_at,
                    current_period_start=current_period_start,
                    current_period_end=current_period_end,
                    updated_at=func.now(),
                )
            )

        if sa_conn is not None:
            _advance(sa_conn)
            return
        with control_session() as session_conn:
            _advance(session_conn)

    def list_pending_module_warnings(
        self,
        as_of: datetime,
        warning_cutoff: datetime,
        *,
        conn: TransactionHandle | None = None,
    ) -> list[dict[str, Any]]:
        sa_conn = narrow_connection(conn)

        def _query(active_conn: Connection) -> list[dict[str, Any]]:
            rows = (
                orm_session(active_conn)
                .execute(
                    select(CompanyModuleSubscriptionModel, CompanyModel, CompanySubscriptionModel)
                    .join(
                        CompanyModel, CompanyModel.id == CompanyModuleSubscriptionModel.company_id
                    )
                    .join(
                        CompanySubscriptionModel,
                        CompanySubscriptionModel.company_id == CompanyModel.id,
                    )
                    .where(
                        CompanyModuleSubscriptionModel.status == "pending_deletion",
                        CompanyModuleSubscriptionModel.warning_email_sent_at.is_(None),
                        CompanyModuleSubscriptionModel.purge_after.is_not(None),
                        CompanyModuleSubscriptionModel.purge_after > as_of,
                        CompanyModuleSubscriptionModel.purge_after <= warning_cutoff,
                        CompanyModel.status != "purged",
                        not_(
                            and_(
                                CompanySubscriptionModel.status == "pending_deletion",
                                CompanySubscriptionModel.purge_after.is_not(None),
                                CompanySubscriptionModel.purge_after <= as_of,
                            )
                        ),
                    )
                    .order_by(CompanyModuleSubscriptionModel.purge_after.asc())
                )
                .all()
            )
            catalog_map = get_module_catalog_map(conn=active_conn)
            return [
                {
                    "id": cms.id,
                    "company_id": cms.company_id,
                    "module_code": str(cms.module_code),
                    "purge_after": cms.purge_after,
                    "slug": str(comp.slug),
                    "company_name": str(comp.name),
                    "owner_email": str(comp.owner_email),
                    "module_name": str(
                        catalog_map.get(str(cms.module_code), {}).get("name", cms.module_code)
                    ),
                }
                for cms, comp, _sub in rows
            ]

        if sa_conn is not None:
            return _query(sa_conn)
        with control_session() as session_conn:
            return _query(session_conn)

    def mark_module_warning_sent(
        self,
        module_sub_id: UUID,
        sent_at: datetime,
        *,
        conn: TransactionHandle | None = None,
    ) -> None:
        sa_conn = narrow_connection(conn)

        def _mark(active_conn: Connection) -> None:
            orm_session(active_conn).execute(
                update(CompanyModuleSubscriptionModel)
                .where(
                    CompanyModuleSubscriptionModel.id == module_sub_id,
                    CompanyModuleSubscriptionModel.warning_email_sent_at.is_(None),
                )
                .values(warning_email_sent_at=sent_at)
            )

        if sa_conn is not None:
            _mark(sa_conn)
            return
        with control_session() as session_conn:
            _mark(session_conn)

    def list_expired_module_purges(
        self,
        as_of: datetime,
        *,
        conn: TransactionHandle | None = None,
    ) -> list[dict[str, Any]]:
        sa_conn = narrow_connection(conn)

        def _query(active_conn: Connection) -> list[dict[str, Any]]:
            rows = (
                orm_session(active_conn)
                .execute(
                    select(CompanyModuleSubscriptionModel, CompanyModel)
                    .join(
                        CompanyModel, CompanyModel.id == CompanyModuleSubscriptionModel.company_id
                    )
                    .where(
                        CompanyModuleSubscriptionModel.status == "pending_deletion",
                        CompanyModuleSubscriptionModel.purge_after.is_not(None),
                        CompanyModuleSubscriptionModel.purge_after <= as_of,
                    )
                )
                .all()
            )
            catalog_map = get_module_catalog_map(conn=active_conn)
            return [
                {
                    "id": cms.id,
                    "company_id": cms.company_id,
                    "module_code": str(cms.module_code),
                    "slug": str(comp.slug),
                    "company_name": str(comp.name),
                    "schema_name": str(comp.schema_name),
                    "owner_email": str(comp.owner_email),
                    "module_name": str(
                        catalog_map.get(str(cms.module_code), {}).get("name", cms.module_code)
                    ),
                }
                for cms, comp in rows
            ]

        if sa_conn is not None:
            return _query(sa_conn)
        with control_session() as session_conn:
            return _query(session_conn)

    def lock_and_verify_module_purge(
        self,
        company_id: UUID,
        module_sub_id: UUID,
        as_of: datetime,
        *,
        conn: TransactionHandle,
    ) -> bool:
        sa_conn = narrow_connection(conn)
        if sa_conn is None:
            raise TypeError("Expected SQLAlchemy Connection, got None")
        db = orm_session(sa_conn)
        sub_lock = db.scalar(
            select(CompanySubscriptionModel)
            .where(CompanySubscriptionModel.company_id == company_id)
            .with_for_update()
        )
        if sub_lock is None or str(sub_lock.status) == "purged":
            return False
        locked_mod = db.scalar(
            select(CompanyModuleSubscriptionModel)
            .where(
                CompanyModuleSubscriptionModel.id == module_sub_id,
                CompanyModuleSubscriptionModel.status == "pending_deletion",
                CompanyModuleSubscriptionModel.purge_after.is_not(None),
                CompanyModuleSubscriptionModel.purge_after <= as_of,
            )
            .with_for_update()
        )
        return locked_mod is not None

    def mark_module_purged(
        self,
        company_id: UUID,
        module_sub_id: UUID,
        *,
        conn: TransactionHandle | None = None,
    ) -> list[str]:
        sa_conn = narrow_connection(conn)

        def _mark(active_conn: Connection) -> tuple[list[str], str | None]:
            db = orm_session(active_conn)
            raw_slug = db.scalar(select(CompanyModel.slug).where(CompanyModel.id == company_id))
            db.execute(
                update(CompanyModuleSubscriptionModel)
                .where(CompanyModuleSubscriptionModel.id == module_sub_id)
                .values(
                    status="purged",
                    version_lock=CompanyModuleSubscriptionModel.version_lock + 1,
                )
            )
            return (
                _sync_enabled_modules(active_conn, company_id),
                str(raw_slug) if raw_slug is not None else None,
            )

        if sa_conn is not None:
            enabled, slug = _mark(sa_conn)
            _invalidate_company_caches(slug, company_id, conn=sa_conn)
            return enabled
        with control_session() as session_conn:
            enabled, slug = _mark(session_conn)
        _invalidate_company_caches(slug, company_id)
        return enabled

    def list_pending_company_warnings(
        self,
        as_of: datetime,
        warning_cutoff: datetime,
        *,
        conn: TransactionHandle | None = None,
    ) -> list[dict[str, Any]]:
        sa_conn = narrow_connection(conn)

        def _query(active_conn: Connection) -> list[dict[str, Any]]:
            rows = (
                orm_session(active_conn)
                .execute(
                    select(CompanySubscriptionModel, CompanyModel)
                    .join(CompanyModel, CompanyModel.id == CompanySubscriptionModel.company_id)
                    .where(
                        CompanySubscriptionModel.status == "pending_deletion",
                        CompanySubscriptionModel.warning_email_sent_at.is_(None),
                        CompanySubscriptionModel.purge_after.is_not(None),
                        CompanySubscriptionModel.purge_after > as_of,
                        CompanySubscriptionModel.purge_after <= warning_cutoff,
                        CompanyModel.status != "purged",
                    )
                    .order_by(CompanySubscriptionModel.purge_after.asc())
                )
                .all()
            )
            plans_map = get_plans_map(conn=active_conn)
            return [
                {
                    "id": sub.id,
                    "company_id": sub.company_id,
                    "plan_code": str(sub.plan_code),
                    "purge_after": sub.purge_after,
                    "slug": str(comp.slug),
                    "company_name": str(comp.name),
                    "owner_email": str(comp.owner_email),
                    "plan_name": str(
                        plans_map.get(str(sub.plan_code), {}).get("name", sub.plan_code)
                    ),
                }
                for sub, comp in rows
            ]

        if sa_conn is not None:
            return _query(sa_conn)
        with control_session() as session_conn:
            return _query(session_conn)

    def mark_company_warning_sent(
        self,
        sub_id: UUID,
        sent_at: datetime,
        *,
        conn: TransactionHandle | None = None,
    ) -> None:
        sa_conn = narrow_connection(conn)

        def _mark(active_conn: Connection) -> None:
            orm_session(active_conn).execute(
                update(CompanySubscriptionModel)
                .where(
                    CompanySubscriptionModel.id == sub_id,
                    CompanySubscriptionModel.warning_email_sent_at.is_(None),
                )
                .values(warning_email_sent_at=sent_at)
            )

        if sa_conn is not None:
            _mark(sa_conn)
            return
        with control_session() as session_conn:
            _mark(session_conn)

    def list_expired_company_purges(
        self,
        as_of: datetime,
        *,
        conn: TransactionHandle | None = None,
    ) -> list[dict[str, Any]]:
        sa_conn = narrow_connection(conn)

        def _query(active_conn: Connection) -> list[dict[str, Any]]:
            rows = (
                orm_session(active_conn)
                .execute(
                    select(CompanySubscriptionModel, CompanyModel)
                    .join(CompanyModel, CompanyModel.id == CompanySubscriptionModel.company_id)
                    .where(
                        CompanySubscriptionModel.status == "pending_deletion",
                        CompanySubscriptionModel.purge_after.is_not(None),
                        CompanySubscriptionModel.purge_after <= as_of,
                    )
                )
                .all()
            )
            return [
                {
                    "id": sub.id,
                    "company_id": sub.company_id,
                    "plan_code": str(sub.plan_code),
                    "slug": str(comp.slug),
                    "company_name": str(comp.name),
                    "schema_name": str(comp.schema_name),
                    "owner_email": str(comp.owner_email),
                }
                for sub, comp in rows
            ]

        if sa_conn is not None:
            return _query(sa_conn)
        with control_session() as session_conn:
            return _query(session_conn)

    def lock_and_verify_company_purge(
        self,
        sub_id: UUID,
        as_of: datetime,
        *,
        conn: TransactionHandle,
    ) -> bool:
        sa_conn = narrow_connection(conn)
        if sa_conn is None:
            raise TypeError("Expected SQLAlchemy Connection, got None")
        locked = orm_session(sa_conn).scalar(
            select(CompanySubscriptionModel)
            .where(
                CompanySubscriptionModel.id == sub_id,
                CompanySubscriptionModel.status == "pending_deletion",
                CompanySubscriptionModel.purge_after.is_not(None),
                CompanySubscriptionModel.purge_after <= as_of,
            )
            .with_for_update()
        )
        return locked is not None

    def mark_company_purged(
        self,
        company_id: UUID,
        sub_id: UUID,
        *,
        conn: TransactionHandle | None = None,
    ) -> None:
        sa_conn = narrow_connection(conn)

        def _mark(active_conn: Connection) -> str | None:
            db = orm_session(active_conn)
            raw_slug = db.scalar(select(CompanyModel.slug).where(CompanyModel.id == company_id))
            db.execute(
                update(CompanySubscriptionModel)
                .where(CompanySubscriptionModel.id == sub_id)
                .values(status="purged", enabled_modules=[], updated_at=func.now())
            )
            db.execute(
                update(CompanyModuleSubscriptionModel)
                .where(
                    CompanyModuleSubscriptionModel.company_id == company_id,
                    CompanyModuleSubscriptionModel.status != "purged",
                )
                .values(
                    status="purged",
                    version_lock=CompanyModuleSubscriptionModel.version_lock + 1,
                )
            )
            db.execute(
                update(CompanyModel)
                .where(CompanyModel.id == company_id)
                .values(
                    status="purged",
                    version_lock=CompanyModel.version_lock + 1,
                )
            )
            return str(raw_slug) if raw_slug is not None else None

        if sa_conn is not None:
            slug = _mark(sa_conn)
            _invalidate_company_caches(slug, company_id, invalidate_principals=True, conn=sa_conn)
            return
        with control_session() as session_conn:
            slug = _mark(session_conn)
        _invalidate_company_caches(slug, company_id, invalidate_principals=True)

    def count_subscriptions_by_plan(
        self,
        *,
        active_only: bool = True,
        conn: TransactionHandle | None = None,
    ) -> dict[str, int]:
        sa_conn = narrow_connection(conn)

        def _query(active_conn: Connection) -> dict[str, int]:
            stmt = select(
                CompanySubscriptionModel.plan_code,
                func.count(CompanySubscriptionModel.id),
            ).group_by(CompanySubscriptionModel.plan_code)
            if active_only:
                stmt = stmt.where(CompanySubscriptionModel.status == "active")
            rows = orm_session(active_conn).execute(stmt).all()
            return {str(code): int(cnt) for code, cnt in rows}

        if sa_conn is not None:
            return _query(sa_conn)
        with control_read_session() as session_conn:
            return _query(session_conn)

    def count_active_module_subscriptions_map(
        self,
        *,
        conn: TransactionHandle | None = None,
    ) -> dict[str, int]:
        sa_conn = narrow_connection(conn)

        def _query(active_conn: Connection) -> dict[str, int]:
            rows = (
                orm_session(active_conn)
                .execute(
                    select(
                        CompanyModuleSubscriptionModel.module_code,
                        func.count(CompanyModuleSubscriptionModel.id),
                    )
                    .where(CompanyModuleSubscriptionModel.status == "active")
                    .group_by(CompanyModuleSubscriptionModel.module_code)
                )
                .all()
            )
            return {str(code): int(cnt) for code, cnt in rows}

        if sa_conn is not None:
            return _query(sa_conn)
        with control_read_session() as session_conn:
            return _query(session_conn)
