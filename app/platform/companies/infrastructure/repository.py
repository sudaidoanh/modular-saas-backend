from __future__ import annotations

import json
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import text

from app.platform.plans.infrastructure.repository import SqlAlchemyPlanRepository
from app.shared_kernel.domain.constants import ModuleKey, PlanCode
from app.shared_kernel.domain.exceptions import ConflictError, NotFoundError, ValidationError
from app.shared_kernel.domain.value_objects import CompanyContext, schema_name_for_company
from app.shared_kernel.infrastructure.db.company_ddl import provision_company_schema
from app.shared_kernel.infrastructure.db.migrations import record_company_migrations
from app.shared_kernel.infrastructure.db.session import admin_transaction, control_session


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

    def list_companies(self) -> list[dict[str, Any]]:
        with control_session() as conn:
            rows = (
                conn.execute(
                    text(
                        "SELECT c.id, c.slug, c.name, c.industry, c.schema_name, c.owner_email, "
                        "c.status, c.version_lock, c.created_at, s.plan_code, s.enabled_modules, "
                        "p.monthly_price_cents, p.max_branches "
                        "FROM public.companies c "
                        "JOIN public.company_subscriptions s ON s.company_id = c.id "
                        "JOIN public.plans p ON p.code = s.plan_code "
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
                        f"p.monthly_price_cents, p.max_branches {from_clause}{where_sql} "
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

        plan = SqlAlchemyPlanRepository().get_plan(plan_code)
        if not plan:
            raise ValidationError(f"Unknown subscription plan '{plan_code}'")

        company_id = uuid4()
        included = list(plan["included_modules"])
        with admin_transaction() as conn:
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
                    "(id, company_id, plan_code, enabled_modules, status) "
                    "VALUES (:id, :cid, :pcode, CAST(:mods AS jsonb), 'active')"
                ),
                {
                    "id": uuid4(),
                    "cid": company_id,
                    "pcode": plan_code,
                    "mods": json.dumps(included),
                },
            )
            provision_company_schema(conn, schema_name)
            record_company_migrations(conn, schema_name)

        return CompanyContext(
            company_id=company_id,
            slug=clean_slug,
            name=name.strip(),
            industry=industry.strip().lower(),
            schema_name=schema_name,
            plan_code=plan_code,
            max_branches=int(plan["max_branches"]),
            enabled_modules=frozenset(ModuleKey(m) for m in included),
            owner_email=owner_email.strip().lower(),
        )

    def switch_subscription_plan(self, company_id: UUID, plan_code: str) -> dict[str, Any]:
        plan = SqlAlchemyPlanRepository().get_plan(plan_code)
        if not plan:
            raise ValidationError(f"Unknown subscription plan '{plan_code}'")
        with control_session() as conn:
            conn.execute(
                text(
                    "UPDATE public.company_subscriptions "
                    "SET plan_code = :pcode, enabled_modules = CAST(:mods AS jsonb), "
                    "status = 'active', updated_at = NOW() WHERE company_id = :cid"
                ),
                {
                    "pcode": plan_code,
                    "mods": json.dumps(plan["included_modules"]),
                    "cid": company_id,
                },
            )
        return plan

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
