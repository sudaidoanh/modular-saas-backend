from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import text

from app.organization.branches.presentation.router import SqlAlchemyBranchRepository
from app.organization.workspace.presentation.router import SqlAlchemyWorkspaceRepository
from app.platform.billing.infrastructure.repository import SqlAlchemyBillingRepository
from app.shared_kernel.domain.constants import APP_RUNTIME_ROLE, COMPANY_TABLES, Permission
from app.shared_kernel.domain.value_objects import (
    AuthPrincipal,
    CompanyContext,
    permissions_for_role,
)
from app.shared_kernel.infrastructure.cloud.factory import CloudServices
from app.shared_kernel.infrastructure.config import get_settings
from app.shared_kernel.infrastructure.db.session import company_session, control_session
from app.shared_kernel.presentation.dependencies import (
    get_cloud_services,
    get_company_context,
    require_company_permission,
)

router = APIRouter(tags=["isolation_and_health"])


def _safe_secret_info(cloud: CloudServices) -> dict[str, Any]:
    try:
        return cloud.secrets.describe_secret(get_settings().aws_jwt_secret_name)
    except Exception as exc:
        return {"provider": cloud.provider, "status": "unreachable", "detail": str(exc)}


@router.get("/api/health")
def health(cloud: CloudServices = Depends(get_cloud_services)) -> dict[str, Any]:
    return {
        "status": "ok",
        "cloud_provider": cloud.provider,
        "mailpit_ui_url": get_settings().mailpit_ui_url,
    }


@router.get("/api/health/live")
def liveness() -> dict[str, str]:
    return {"status": "alive"}


@router.get("/api/health/ready")
def readiness() -> dict[str, str]:
    try:
        with control_session() as conn:
            if int(conn.execute(text("SELECT 1")).scalar_one()) == 1:
                return {"status": "ready"}
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"DB not ready: {exc}") from exc
    raise HTTPException(status_code=503, detail="DB not ready")


@router.get("/api/admin/dashboard")
def admin_dashboard(
    ctx: CompanyContext = Depends(get_company_context),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.DASHBOARD_VIEW)),
    cloud: CloudServices = Depends(get_cloud_services),
) -> dict[str, Any]:
    with company_session(ctx) as conn:
        stats = (
            conn.execute(
                text(
                    """
                    SELECT
                        (SELECT COUNT(*) FROM branches) AS branch_count,
                        (SELECT COUNT(*) FROM categories) AS category_count,
                        (SELECT COUNT(*) FROM products) AS product_count,
                        (SELECT COUNT(*) FROM orders) AS order_count,
                        (SELECT COUNT(*) FROM orders
                            WHERE payment_status IN ('paid', 'partially_refunded'))
                            AS paid_order_count,
                        (SELECT COALESCE(
                            SUM(GREATEST(total_cents - refunded_cents, 0))
                                FILTER (WHERE payment_status IN ('paid', 'partially_refunded')),
                            0
                        ) FROM orders) AS revenue_cents,
                        (SELECT COUNT(*) FROM employees) AS employee_count,
                        (SELECT COUNT(*) FROM journal_entries) AS journal_count,
                        (SELECT COUNT(*) FROM blog_posts) AS blog_count,
                        (SELECT COUNT(*) FROM lookup_records) AS lookup_record_count
                    """
                )
            )
            .mappings()
            .one()
        )
    billing = SqlAlchemyBillingRepository().list_company_billing(ctx.company_id)
    role = principal.role_for_company(ctx.slug)
    return {
        "company": {
            "id": str(ctx.company_id),
            "slug": ctx.slug,
            "name": ctx.name,
            "industry": ctx.industry,
            "schema_name": ctx.schema_name,
            "plan_code": ctx.plan_code,
            "max_branches": ctx.max_branches,
            "enabled_modules": sorted(m.value for m in ctx.enabled_modules),
        },
        "branches": SqlAlchemyBranchRepository().list_branches(ctx),
        "metrics": {
            **dict(stats),
            "current_month_commission_1pct_cents": billing["current_month_estimated_fee_cents"],
        },
        "billing_summary": {
            "current_billing_month": billing["current_billing_month"],
            "next_settlement_date": billing["next_settlement_date"],
            "estimated_1pct_fee_cents": billing["current_month_estimated_fee_cents"],
            "unpaid_invoices": sum(
                1 for i in billing["invoices"] if i["status"] in ("issued", "overdue")
            ),
        },
        "cloud": {"provider": cloud.provider, "secret_metadata": _safe_secret_info(cloud)},
        "ui_config": SqlAlchemyWorkspaceRepository().get_config(ctx),
        "actor": {
            "email": principal.email,
            "full_name": principal.full_name,
            "role": role.value if role else None,
            "branch_scope_id": principal.branch_scope_for(ctx.slug),
            "permissions": sorted(p.value for p in permissions_for_role(role)) if role else [],
        },
    }


@router.get("/api/admin/isolation-proof")
def isolation_proof(
    ctx: CompanyContext = Depends(get_company_context),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.ISOLATION_INSPECT)),
) -> dict[str, Any]:
    with company_session(ctx) as conn:
        role_row = (
            conn.execute(
                text(
                    "SELECT current_user, r.rolsuper, r.rolbypassrls, "
                    "current_setting('search_path') AS sp, "
                    "current_setting('app.current_company_id', true) AS cid "
                    "FROM pg_roles r WHERE r.rolname = current_user"
                )
            )
            .mappings()
            .one()
        )
        rls_rows = (
            conn.execute(
                text(
                    "SELECT c.relname AS table_name, c.relrowsecurity AS rls_enabled, "
                    "c.relforcerowsecurity AS rls_forced "
                    "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE n.nspname = :sname AND c.relkind = 'r' ORDER BY c.relname"
                ),
                {"sname": ctx.schema_name},
            )
            .mappings()
            .all()
        )
        own_branches = int(conn.execute(text("SELECT COUNT(*) FROM branches")).scalar_one())

        foreign_uuid = str(uuid4())
        conn.execute(text("SAVEPOINT rls_probe"))
        conn.execute(
            text("SELECT set_config('app.current_company_id', :fid, true)"),
            {"fid": foreign_uuid},
        )
        spoofed_visible = int(conn.execute(text("SELECT COUNT(*) FROM branches")).scalar_one())

        spoofed_write_blocked = False
        try:
            conn.execute(text("SAVEPOINT rls_write_probe"))
            conn.execute(
                text(
                    "INSERT INTO branches (id, company_id, code, name) "
                    "VALUES (:id, :wrong_cid, 'INJ-01', 'Injected Branch')"
                ),
                {"id": uuid4(), "wrong_cid": ctx.company_id},
            )
            conn.execute(text("RELEASE SAVEPOINT rls_write_probe"))
        except Exception:
            conn.execute(text("ROLLBACK TO SAVEPOINT rls_write_probe"))
            spoofed_write_blocked = True

        conn.execute(text("ROLLBACK TO SAVEPOINT rls_probe"))

    all_forced = len(rls_rows) == len(COMPANY_TABLES) and all(
        bool(r["rls_enabled"]) and bool(r["rls_forced"]) for r in rls_rows
    )
    return {
        "verified_at": datetime.now(UTC).isoformat(),
        "layer_1_schema": {
            "schema_name": ctx.schema_name,
            "active_search_path": str(role_row["sp"]),
            "passed": str(role_row["sp"]).split(",")[0].strip().strip('"') == ctx.schema_name,
        },
        "layer_2_db_role": {
            "current_user": str(role_row["current_user"]),
            "rolsuper": bool(role_row["rolsuper"]),
            "rolbypassrls": bool(role_row["rolbypassrls"]),
            "passed": (
                str(role_row["current_user"]) == APP_RUNTIME_ROLE
                and not bool(role_row["rolsuper"])
                and not bool(role_row["rolbypassrls"])
            ),
        },
        "layer_3_force_rls": {
            "active_company_id": str(role_row["cid"]),
            "tables": [dict(r) for r in rls_rows],
            "all_tables_forced": all_forced,
            "own_company_visible_branches": own_branches,
            "spoofed_company_visible_branches": spoofed_visible,
            "cross_company_write_blocked": spoofed_write_blocked,
            "passed": all_forced and spoofed_visible == 0 and spoofed_write_blocked,
        },
    }
