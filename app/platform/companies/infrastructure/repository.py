from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Connection, text

from app.modules.accounting.infrastructure.repository import SqlAlchemyAccountingRepository
from app.platform.plans.infrastructure.repository import SqlAlchemyPlanRepository
from app.shared_kernel.domain.constants import DB_OWNER_ROLE, ModuleKey, PlanCode
from app.shared_kernel.domain.exceptions import ConflictError, NotFoundError, ValidationError
from app.shared_kernel.domain.rules import (
    DEFAULT_RETENTION_DAYS,
    add_calendar_months,
    calculate_discounted_module_price,
    days_remaining_until,
)
from app.shared_kernel.domain.value_objects import CompanyContext, schema_name_for_company
from app.shared_kernel.infrastructure.db.alembic_runner import (
    upgrade_company_core,
    upgrade_company_module,
)
from app.shared_kernel.infrastructure.db.migrations import (
    record_company_migrations,
    record_company_module_migration,
)
from app.shared_kernel.infrastructure.db.session import control_session, owner_transaction


def _sync_enabled_modules(conn: Connection, company_id: UUID) -> list[str]:
    active_rows = (
        conn.execute(
            text(
                "SELECT module_code FROM public.company_module_subscriptions "
                "WHERE company_id = :cid AND status = 'active' "
                "ORDER BY module_code ASC"
            ),
            {"cid": company_id},
        )
        .scalars()
        .all()
    )
    enabled = [str(code) for code in active_rows]
    conn.execute(
        text(
            "UPDATE public.company_subscriptions "
            "SET enabled_modules = CAST(:mods AS jsonb), updated_at = NOW() "
            "WHERE company_id = :cid"
        ),
        {"mods": json.dumps(enabled), "cid": company_id},
    )
    return enabled


class SqlAlchemyCompanyRepository:
    def get_active_company_by_slug(self, slug: str) -> CompanyContext:
        with control_session() as conn:
            row = (
                conn.execute(
                    text(
                        "SELECT c.id, c.slug, c.name, c.industry, c.schema_name, c.owner_email, "
                        "s.plan_code, s.enabled_modules, p.max_branches "
                        "FROM public.companies c "
                        "JOIN public.company_subscriptions s ON s.company_id = c.id "
                        "JOIN public.plans p ON p.code = s.plan_code "
                        "WHERE c.slug = :slug AND c.status = 'active'"
                    ),
                    {"slug": slug},
                )
                .mappings()
                .first()
            )
            if not row:
                raise NotFoundError(f"Company '{slug}' not found")
            modules = frozenset(ModuleKey(m) for m in (row["enabled_modules"] or []))
            return CompanyContext(
                company_id=row["id"],
                slug=str(row["slug"]),
                name=str(row["name"]),
                industry=str(row["industry"]),
                schema_name=str(row["schema_name"]),
                plan_code=str(row["plan_code"]),
                max_branches=int(row["max_branches"]),
                enabled_modules=modules,
                owner_email=str(row["owner_email"]),
            )

    def get_companies_by_ids(
        self,
        company_ids: Sequence[UUID],
        *,
        active_only: bool = False,
        conn: Connection | None = None,
    ) -> dict[UUID, dict[str, Any]]:
        unique_ids = list(dict.fromkeys(company_ids))
        if not unique_ids:
            return {}

        def _query(active_conn: Connection) -> dict[UUID, dict[str, Any]]:
            status_clause = " AND status = 'active'" if active_only else ""
            rows = (
                active_conn.execute(
                    text(
                        "SELECT id, slug, name, industry, schema_name, owner_email, status "
                        f"FROM public.companies WHERE id = ANY(:ids){status_clause}"
                    ),
                    {"ids": unique_ids},
                )
                .mappings()
                .all()
            )
            return {
                UUID(str(r["id"])): {
                    "id": str(r["id"]),
                    "slug": str(r["slug"]),
                    "name": str(r["name"]),
                    "industry": str(r["industry"]),
                    "schema_name": str(r["schema_name"]),
                    "owner_email": str(r["owner_email"]),
                    "status": str(r["status"]),
                }
                for r in rows
            }

        if conn is not None:
            return _query(conn)
        with control_session() as session_conn:
            return _query(session_conn)

    def list_companies(self) -> list[dict[str, Any]]:
        with control_session() as conn:
            rows = (
                conn.execute(
                    text(
                        "SELECT c.id, c.slug, c.name, c.industry, c.schema_name, c.owner_email, "
                        "c.status, c.version_lock, c.created_at, s.plan_code, s.enabled_modules, "
                        "p.monthly_price_cents, p.max_branches, p.module_discount_pct "
                        "FROM public.companies c "
                        "JOIN public.company_subscriptions s ON s.company_id = c.id "
                        "JOIN public.plans p ON p.code = s.plan_code "
                        "WHERE c.status <> 'purged' "
                        "ORDER BY c.created_at ASC"
                    )
                )
                .mappings()
                .all()
            )
            return [
                {
                    **dict(r),
                    "id": str(r["id"]),
                    "module_discount_pct": int(r["module_discount_pct"]),
                    "version_lock": int(r["version_lock"]),
                    "created_at": r["created_at"].isoformat(),
                }
                for r in rows
            ]

    def list_companies_paginated(
        self,
        *,
        q: str | None = None,
        status: str | None = None,
        plan_code: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        from_clause = (
            "FROM public.companies c "
            "JOIN public.company_subscriptions s ON s.company_id = c.id "
            "JOIN public.plans p ON p.code = s.plan_code "
        )
        where_clauses = ["1=1"]
        params: dict[str, Any] = {}
        clean_status = status.strip().lower() if status else ""
        if clean_status:
            where_clauses.append("c.status = :st_val")
            params["st_val"] = clean_status
        else:
            where_clauses.append("c.status <> 'purged'")
        clean_plan = plan_code.strip().lower() if plan_code else ""
        if clean_plan:
            where_clauses.append("s.plan_code = :pc_val")
            params["pc_val"] = clean_plan
        clean_q = q.strip() if q else ""
        if clean_q:
            pattern = f"%{clean_q}%"
            where_clauses.append(
                "(c.name ILIKE :q_name OR c.slug ILIKE :q_slug OR c.owner_email ILIKE :q_email)"
            )
            params["q_name"] = pattern
            params["q_slug"] = pattern
            params["q_email"] = pattern

        where_sql = "WHERE " + " AND ".join(where_clauses)
        offset = (page - 1) * page_size
        with control_session() as conn:
            total_count = int(
                conn.execute(text(f"SELECT COUNT(*) {from_clause}{where_sql}"), params).scalar_one()
            )
            rows = (
                conn.execute(
                    text(
                        "SELECT c.id, c.slug, c.name, c.industry, c.schema_name, c.owner_email, "
                        "c.status, c.version_lock, c.created_at, s.plan_code, s.enabled_modules, "
                        "p.monthly_price_cents, p.max_branches, p.module_discount_pct "
                        f"{from_clause}{where_sql} "
                        "ORDER BY c.created_at ASC, c.id ASC LIMIT :limit_val OFFSET :offset_val"
                    ),
                    {**params, "limit_val": page_size, "offset_val": offset},
                )
                .mappings()
                .all()
            )
            items = [
                {
                    **dict(r),
                    "id": str(r["id"]),
                    "module_discount_pct": int(r["module_discount_pct"]),
                    "version_lock": int(r["version_lock"]),
                    "created_at": r["created_at"].isoformat(),
                }
                for r in rows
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

        plan_repo = SqlAlchemyPlanRepository()
        plan = plan_repo.get_plan(plan_code)
        if not plan:
            raise ValidationError(f"Unknown subscription plan '{plan_code}'")

        company_id = uuid4()
        default_modules = list(plan.get("default_modules") or [ModuleKey.BLOG.value])
        now = datetime.now(UTC)
        anchor_day = now.day
        next_billing_at = add_calendar_months(now, 1, anchor_day=anchor_day)

        with owner_transaction() as conn:
            exists = conn.execute(
                text("SELECT 1 FROM public.companies WHERE slug = :slug"), {"slug": clean_slug}
            ).first()
            if exists:
                raise ConflictError(f"Company slug '{clean_slug}' already exists")

            conn.execute(
                text(
                    "INSERT INTO public.companies "
                    "(id, slug, name, industry, schema_name, owner_email, status) "
                    "VALUES (:id, :slug, :name, :ind, :sname, :email, 'active')"
                ),
                {
                    "id": company_id,
                    "slug": clean_slug,
                    "name": name.strip(),
                    "ind": industry.strip().lower(),
                    "sname": schema_name,
                    "email": owner_email.strip().lower(),
                },
            )
            conn.execute(
                text(
                    "INSERT INTO public.company_subscriptions "
                    "(id, company_id, plan_code, enabled_modules, status, "
                    "registered_at, billing_anchor_day, next_billing_at) "
                    "VALUES (:id, :cid, :pcode, CAST(:mods AS jsonb), 'active', "
                    ":reg_at, :anchor_day, :next_bill)"
                ),
                {
                    "id": uuid4(),
                    "cid": company_id,
                    "pcode": plan_code,
                    "mods": json.dumps(default_modules),
                    "reg_at": now,
                    "anchor_day": anchor_day,
                    "next_bill": next_billing_at,
                },
            )

            upgrade_company_core(conn, schema_name)
            record_company_migrations(conn, schema_name)

            for mod_code in default_modules:
                mk = ModuleKey(mod_code)
                upgrade_company_module(conn, schema_name, mk)
                record_company_module_migration(conn, schema_name, mk)
                conn.execute(
                    text(
                        "INSERT INTO public.company_module_subscriptions "
                        "(id, company_id, module_code, status, effective_price_cents, "
                        "subscribed_at, migrated_at) "
                        "VALUES (:id, :cid, :mcode, 'active', 0, :sub_at, :mig_at) "
                        "ON CONFLICT (company_id, module_code) DO NOTHING"
                    ),
                    {
                        "id": uuid4(),
                        "cid": company_id,
                        "mcode": mk.value,
                        "sub_at": now,
                        "mig_at": now,
                    },
                )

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
        plan = SqlAlchemyPlanRepository().get_plan(plan_code)
        if not plan:
            raise ValidationError(f"Unknown subscription plan '{plan_code}'")
        discount_pct = int(plan["module_discount_pct"])

        with control_session() as conn:
            conn.execute(
                text(
                    "UPDATE public.company_subscriptions "
                    "SET plan_code = :pcode, status = 'active', "
                    "cancelled_at = NULL, purge_after = NULL, warning_email_sent_at = NULL, "
                    "updated_at = NOW() "
                    "WHERE company_id = :cid"
                ),
                {"pcode": plan_code, "cid": company_id},
            )
            active_mods = (
                conn.execute(
                    text(
                        "SELECT cms.id, mc.base_monthly_price_cents, mc.is_default_free "
                        "FROM public.company_module_subscriptions cms "
                        "JOIN public.module_catalog mc ON mc.code = cms.module_code "
                        "WHERE cms.company_id = :cid AND cms.status = 'active'"
                    ),
                    {"cid": company_id},
                )
                .mappings()
                .all()
            )
            for mod in active_mods:
                new_price = (
                    0
                    if bool(mod["is_default_free"])
                    else calculate_discounted_module_price(
                        int(mod["base_monthly_price_cents"]), discount_pct
                    )
                )
                conn.execute(
                    text(
                        "UPDATE public.company_module_subscriptions "
                        "SET effective_price_cents = :price, version_lock = version_lock + 1 "
                        "WHERE id = :id"
                    ),
                    {"price": new_price, "id": mod["id"]},
                )
        return plan

    def get_company_subscription_details(self, company_id: UUID) -> dict[str, Any]:
        with control_session() as conn:
            row = (
                conn.execute(
                    text(
                        "SELECT s.plan_code, s.status AS plan_status, s.registered_at, "
                        "s.billing_anchor_day, s.next_billing_at, s.cancelled_at, "
                        "s.purge_after, s.warning_email_sent_at, "
                        "p.name AS plan_name, p.monthly_price_cents, p.max_branches, "
                        "p.module_discount_pct "
                        "FROM public.company_subscriptions s "
                        "JOIN public.plans p ON p.code = s.plan_code "
                        "WHERE s.company_id = :cid"
                    ),
                    {"cid": company_id},
                )
                .mappings()
                .first()
            )
            if not row:
                raise NotFoundError(f"Subscription for company '{company_id}' not found")
            purge_after = row["purge_after"]
            return {
                "plan_code": str(row["plan_code"]),
                "plan_name": str(row["plan_name"]),
                "plan_status": str(row["plan_status"]),
                "monthly_price_cents": int(row["monthly_price_cents"]),
                "max_branches": int(row["max_branches"]),
                "module_discount_pct": int(row["module_discount_pct"]),
                "registered_at": row["registered_at"].isoformat() if row["registered_at"] else None,
                "billing_anchor_day": int(row["billing_anchor_day"]),
                "next_billing_at": (
                    row["next_billing_at"].isoformat() if row["next_billing_at"] else None
                ),
                "plan_cancelled_at": (
                    row["cancelled_at"].isoformat() if row["cancelled_at"] else None
                ),
                "plan_purge_after": purge_after.isoformat() if purge_after else None,
                "plan_days_remaining": (
                    days_remaining_until(purge_after)
                    if purge_after and str(row["plan_status"]) == "pending_deletion"
                    else None
                ),
                "plan_warning_email_sent": row["warning_email_sent_at"] is not None,
            }

    def list_company_module_catalog(self, ctx: CompanyContext) -> list[dict[str, Any]]:
        with control_session() as conn:
            plan_row = (
                conn.execute(
                    text(
                        "SELECT p.module_discount_pct "
                        "FROM public.company_subscriptions s "
                        "JOIN public.plans p ON p.code = s.plan_code "
                        "WHERE s.company_id = :cid"
                    ),
                    {"cid": ctx.company_id},
                )
                .mappings()
                .first()
            )
            discount_pct = int(plan_row["module_discount_pct"]) if plan_row else 0
            rows = (
                conn.execute(
                    text(
                        "SELECT mc.code, mc.name, mc.description, mc.base_monthly_price_cents, "
                        "mc.depends_on, mc.is_default_free, mc.sort_order, "
                        "cms.status AS sub_status, cms.effective_price_cents, "
                        "cms.subscribed_at, cms.cancelled_at, cms.purge_after, "
                        "cms.warning_email_sent_at, cms.migrated_at "
                        "FROM public.module_catalog mc "
                        "LEFT JOIN public.company_module_subscriptions cms "
                        "  ON cms.module_code = mc.code AND cms.company_id = :cid "
                        "ORDER BY mc.sort_order ASC, mc.code ASC"
                    ),
                    {"cid": ctx.company_id},
                )
                .mappings()
                .all()
            )

        items: list[dict[str, Any]] = []
        for r in rows:
            base_price = int(r["base_monthly_price_cents"])
            is_free = bool(r["is_default_free"])
            computed_price = (
                0 if is_free else calculate_discounted_module_price(base_price, discount_pct)
            )
            sub_status = str(r["sub_status"]) if r["sub_status"] else "not_subscribed"
            purge_after = r["purge_after"]
            days_left = (
                days_remaining_until(purge_after)
                if sub_status == "pending_deletion" and purge_after is not None
                else None
            )
            items.append(
                {
                    "code": str(r["code"]),
                    "name": str(r["name"]),
                    "description": str(r["description"]),
                    "base_monthly_price_cents": base_price,
                    "effective_price_cents": computed_price,
                    "is_default_free": is_free,
                    "depends_on": list(r["depends_on"] or []),
                    "sort_order": int(r["sort_order"]),
                    "status": sub_status,
                    "subscribed_at": (
                        r["subscribed_at"].isoformat() if r["subscribed_at"] else None
                    ),
                    "cancelled_at": (r["cancelled_at"].isoformat() if r["cancelled_at"] else None),
                    "purge_after": purge_after.isoformat() if purge_after else None,
                    "days_remaining": days_left,
                    "warning_email_sent": r["warning_email_sent_at"] is not None,
                    "migrated_at": r["migrated_at"].isoformat() if r["migrated_at"] else None,
                }
            )
        return items

    def list_retention_notices(self, company_id: UUID) -> list[dict[str, Any]]:
        notices: list[dict[str, Any]] = []
        with control_session() as conn:
            plan_row = (
                conn.execute(
                    text(
                        "SELECT s.plan_code, p.name AS plan_name, s.cancelled_at, s.purge_after, "
                        "s.warning_email_sent_at "
                        "FROM public.company_subscriptions s "
                        "JOIN public.plans p ON p.code = s.plan_code "
                        "WHERE s.company_id = :cid AND s.status = 'pending_deletion' "
                        "AND s.purge_after IS NOT NULL"
                    ),
                    {"cid": company_id},
                )
                .mappings()
                .first()
            )
            if plan_row:
                notices.append(
                    {
                        "scope": "plan",
                        "target_code": str(plan_row["plan_code"]),
                        "target_name": str(plan_row["plan_name"]),
                        "status": "pending_deletion",
                        "cancelled_at": (
                            plan_row["cancelled_at"].isoformat()
                            if plan_row["cancelled_at"]
                            else None
                        ),
                        "purge_after": plan_row["purge_after"].isoformat(),
                        "days_remaining": days_remaining_until(plan_row["purge_after"]),
                        "warning_email_sent": plan_row["warning_email_sent_at"] is not None,
                    }
                )

            mod_rows = (
                conn.execute(
                    text(
                        "SELECT cms.module_code, mc.name AS module_name, cms.cancelled_at, "
                        "cms.purge_after, cms.warning_email_sent_at "
                        "FROM public.company_module_subscriptions cms "
                        "JOIN public.module_catalog mc ON mc.code = cms.module_code "
                        "WHERE cms.company_id = :cid AND cms.status = 'pending_deletion' "
                        "AND cms.purge_after IS NOT NULL "
                        "ORDER BY cms.purge_after ASC, cms.module_code ASC"
                    ),
                    {"cid": company_id},
                )
                .mappings()
                .all()
            )
            for m in mod_rows:
                notices.append(
                    {
                        "scope": "module",
                        "target_code": str(m["module_code"]),
                        "target_name": str(m["module_name"]),
                        "status": "pending_deletion",
                        "cancelled_at": (
                            m["cancelled_at"].isoformat() if m["cancelled_at"] else None
                        ),
                        "purge_after": m["purge_after"].isoformat(),
                        "days_remaining": days_remaining_until(m["purge_after"]),
                        "warning_email_sent": m["warning_email_sent_at"] is not None,
                    }
                )

        notices.sort(key=lambda n: str(n["purge_after"]))
        return notices

    def subscribe_module(self, ctx: CompanyContext, module_code: str) -> dict[str, Any]:
        clean_code = module_code.strip().lower()
        catalog_item = SqlAlchemyPlanRepository().get_module_catalog_item(clean_code)
        if not catalog_item:
            raise NotFoundError(f"Module '{module_code}' not found in catalog")
        module_key = ModuleKey(clean_code)
        required_deps = list(catalog_item["depends_on"])
        now = datetime.now(UTC)

        with owner_transaction() as conn:
            plan_row = (
                conn.execute(
                    text(
                        "SELECT s.status AS sub_status, p.module_discount_pct "
                        "FROM public.company_subscriptions s "
                        "JOIN public.plans p ON p.code = s.plan_code "
                        "WHERE s.company_id = :cid "
                        "FOR UPDATE OF s"
                    ),
                    {"cid": ctx.company_id},
                )
                .mappings()
                .first()
            )
            if not plan_row:
                raise NotFoundError(f"Subscription for company '{ctx.company_id}' not found")
            if str(plan_row["sub_status"]) != "active":
                raise ConflictError(
                    "Cannot subscribe to modules while workspace plan is pending deletion"
                )
            discount_pct = int(plan_row["module_discount_pct"])
            active_set = {
                str(code)
                for code in conn.execute(
                    text(
                        "SELECT module_code FROM public.company_module_subscriptions "
                        "WHERE company_id = :cid AND status = 'active'"
                    ),
                    {"cid": ctx.company_id},
                )
                .scalars()
                .all()
            }

            missing_deps = [dep for dep in required_deps if dep not in active_set]
            if missing_deps:
                raise ConflictError(
                    f"Module '{clean_code}' requires active module(s): {', '.join(missing_deps)}"
                )

            effective_price = (
                0
                if bool(catalog_item["is_default_free"])
                else calculate_discounted_module_price(
                    int(catalog_item["base_monthly_price_cents"]), discount_pct
                )
            )

            upgrade_company_module(conn, ctx.schema_name, module_key)
            record_company_module_migration(conn, ctx.schema_name, module_key)
            conn.execute(
                text(
                    "INSERT INTO public.company_module_subscriptions "
                    "(id, company_id, module_code, status, effective_price_cents, "
                    "subscribed_at, cancelled_at, purge_after, warning_email_sent_at, migrated_at) "
                    "VALUES (:id, :cid, :mcode, 'active', :price, :sub_at, "
                    "NULL, NULL, NULL, :mig_at) "
                    "ON CONFLICT (company_id, module_code) DO UPDATE SET "
                    "status = 'active', "
                    "effective_price_cents = EXCLUDED.effective_price_cents, "
                    "cancelled_at = NULL, "
                    "purge_after = NULL, "
                    "warning_email_sent_at = NULL, "
                    "migrated_at = EXCLUDED.migrated_at, "
                    "version_lock = public.company_module_subscriptions.version_lock + 1"
                ),
                {
                    "id": uuid4(),
                    "cid": ctx.company_id,
                    "mcode": clean_code,
                    "price": effective_price,
                    "sub_at": now,
                    "mig_at": now,
                },
            )
            enabled_modules = _sync_enabled_modules(conn, ctx.company_id)

        if module_key == ModuleKey.ACCOUNTING:
            updated_ctx = replace(
                ctx, enabled_modules=frozenset(ModuleKey(m) for m in enabled_modules)
            )
            SqlAlchemyAccountingRepository().seed_chart_of_accounts(updated_ctx)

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
        catalog_item = SqlAlchemyPlanRepository().get_module_catalog_item(clean_code)
        if not catalog_item:
            raise NotFoundError(f"Module '{module_code}' not found in catalog")

        now = datetime.now(UTC)
        purge_after = now + timedelta(days=retention_days)

        with control_session() as conn:
            conn.execute(
                text(
                    "SELECT s.id FROM public.company_subscriptions s "
                    "WHERE s.company_id = :cid FOR UPDATE OF s"
                ),
                {"cid": ctx.company_id},
            ).first()
            current = (
                conn.execute(
                    text(
                        "SELECT id, status FROM public.company_module_subscriptions "
                        "WHERE company_id = :cid AND module_code = :mcode "
                        "FOR UPDATE"
                    ),
                    {"cid": ctx.company_id, "mcode": clean_code},
                )
                .mappings()
                .first()
            )
            if not current or str(current["status"]) != "active":
                raise ValidationError(f"Module '{clean_code}' is not currently active")

            dep_rows = (
                conn.execute(
                    text(
                        "SELECT cms.module_code, mc.depends_on "
                        "FROM public.company_module_subscriptions cms "
                        "JOIN public.module_catalog mc ON mc.code = cms.module_code "
                        "WHERE cms.company_id = :cid AND cms.status = 'active' "
                        "AND cms.module_code <> :mcode"
                    ),
                    {"cid": ctx.company_id, "mcode": clean_code},
                )
                .mappings()
                .all()
            )
            active_dependents = [
                str(r["module_code"]) for r in dep_rows if clean_code in list(r["depends_on"] or [])
            ]
            if active_dependents:
                raise ConflictError(
                    f"Cannot cancel '{clean_code}' while dependent module(s) are active: "
                    f"{', '.join(sorted(active_dependents))}"
                )

            conn.execute(
                text(
                    "UPDATE public.company_module_subscriptions "
                    "SET status = 'pending_deletion', cancelled_at = :cat, "
                    "purge_after = :pat, warning_email_sent_at = NULL, "
                    "version_lock = version_lock + 1 "
                    "WHERE id = :id"
                ),
                {"cat": now, "pat": purge_after, "id": current["id"]},
            )
            enabled_modules = _sync_enabled_modules(conn, ctx.company_id)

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
        catalog_item = SqlAlchemyPlanRepository().get_module_catalog_item(clean_code)
        if not catalog_item:
            raise NotFoundError(f"Module '{module_code}' not found in catalog")
        required_deps = list(catalog_item["depends_on"])
        now = datetime.now(UTC)

        with control_session() as conn:
            plan_row = (
                conn.execute(
                    text(
                        "SELECT p.module_discount_pct "
                        "FROM public.company_subscriptions s "
                        "JOIN public.plans p ON p.code = s.plan_code "
                        "WHERE s.company_id = :cid "
                        "FOR UPDATE OF s"
                    ),
                    {"cid": ctx.company_id},
                )
                .mappings()
                .first()
            )
            current = (
                conn.execute(
                    text(
                        "SELECT id, status, purge_after "
                        "FROM public.company_module_subscriptions "
                        "WHERE company_id = :cid AND module_code = :mcode "
                        "FOR UPDATE"
                    ),
                    {"cid": ctx.company_id, "mcode": clean_code},
                )
                .mappings()
                .first()
            )
            if not current or str(current["status"]) != "pending_deletion":
                raise ValidationError(f"Module '{clean_code}' is not pending deletion")
            purge_after = current["purge_after"]
            if purge_after is None or purge_after <= now:
                raise ConflictError(f"Retention window for module '{clean_code}' has expired")

            active_set = {
                str(code)
                for code in conn.execute(
                    text(
                        "SELECT module_code FROM public.company_module_subscriptions "
                        "WHERE company_id = :cid AND status = 'active'"
                    ),
                    {"cid": ctx.company_id},
                )
                .scalars()
                .all()
            }
            missing_deps = [dep for dep in required_deps if dep not in active_set]
            if missing_deps:
                raise ConflictError(
                    f"Module '{clean_code}' requires active module(s): {', '.join(missing_deps)}"
                )

            discount_pct = int(plan_row["module_discount_pct"]) if plan_row else 0
            effective_price = (
                0
                if bool(catalog_item["is_default_free"])
                else calculate_discounted_module_price(
                    int(catalog_item["base_monthly_price_cents"]), discount_pct
                )
            )

            conn.execute(
                text(
                    "UPDATE public.company_module_subscriptions "
                    "SET status = 'active', effective_price_cents = :price, "
                    "cancelled_at = NULL, purge_after = NULL, warning_email_sent_at = NULL, "
                    "version_lock = version_lock + 1 "
                    "WHERE id = :id"
                ),
                {"price": effective_price, "id": current["id"]},
            )
            enabled_modules = _sync_enabled_modules(conn, ctx.company_id)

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
            current = (
                conn.execute(
                    text(
                        "SELECT status FROM public.company_subscriptions "
                        "WHERE company_id = :cid FOR UPDATE"
                    ),
                    {"cid": ctx.company_id},
                )
                .mappings()
                .first()
            )
            if not current:
                raise NotFoundError("Company subscription not found")
            if str(current["status"]) == "pending_deletion":
                raise ValidationError("Subscription plan is already pending deletion")
            conn.execute(
                text(
                    "UPDATE public.company_subscriptions "
                    "SET status = 'pending_deletion', cancelled_at = :cat, "
                    "purge_after = :pat, warning_email_sent_at = NULL, updated_at = NOW() "
                    "WHERE company_id = :cid"
                ),
                {"cat": now, "pat": purge_after, "cid": ctx.company_id},
            )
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
            current = (
                conn.execute(
                    text(
                        "SELECT status, purge_after FROM public.company_subscriptions "
                        "WHERE company_id = :cid FOR UPDATE"
                    ),
                    {"cid": ctx.company_id},
                )
                .mappings()
                .first()
            )
            if not current or str(current["status"]) != "pending_deletion":
                raise ValidationError("Subscription plan is not pending deletion")
            purge_after = current["purge_after"]
            if purge_after is None or purge_after <= now:
                raise ConflictError("Subscription plan retention window has expired")
            conn.execute(
                text(
                    "UPDATE public.company_subscriptions "
                    "SET status = 'active', cancelled_at = NULL, purge_after = NULL, "
                    "warning_email_sent_at = NULL, updated_at = NOW() "
                    "WHERE company_id = :cid"
                ),
                {"cid": ctx.company_id},
            )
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
        params: dict[str, Any] = {"st": status, "id": company_id}
        where_sql = "WHERE id = :id"
        if expected_version is not None:
            where_sql += " AND version_lock = :expected_version"
            params["expected_version"] = int(expected_version)

        with control_session() as conn:
            row = (
                conn.execute(
                    text(
                        "UPDATE public.companies "
                        "SET status = :st, version_lock = version_lock + 1 "
                        f"{where_sql} "
                        "RETURNING id, slug, name, industry, schema_name, owner_email, "
                        "status, version_lock"
                    ),
                    params,
                )
                .mappings()
                .first()
            )
            if not row:
                cur = (
                    conn.execute(
                        text("SELECT version_lock FROM public.companies WHERE id = :id"),
                        {"id": company_id},
                    )
                    .mappings()
                    .first()
                )
                if cur:
                    raise ConflictError(
                        f"Stale record version: expected v{expected_version}, "
                        f"current v{int(cur['version_lock'])} — reload and retry"
                    )
                raise NotFoundError(f"Company '{company_id}' not found")
            return {
                **dict(row),
                "id": str(row["id"]),
                "version_lock": int(row["version_lock"]),
            }
