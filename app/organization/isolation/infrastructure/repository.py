from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from sqlalchemy import text

from app.modules.accounting.public import count_journal_entries
from app.modules.blog.public import count_blog_posts
from app.modules.commerce.public import count_commerce_summary
from app.modules.hrm.public import count_employees
from app.modules.lookup.public import count_lookup_records
from app.organization.branches.public import count_branches
from app.shared_kernel.domain.constants import APP_RUNTIME_ROLE
from app.shared_kernel.domain.value_objects import CompanyContext
from app.shared_kernel.infrastructure.cache.cache_service import cache_service
from app.shared_kernel.infrastructure.cache.redis_client import (
    is_redis_configured,
    ping_redis,
)
from app.shared_kernel.infrastructure.db.company_ddl import CORE_COMPANY_TABLES
from app.shared_kernel.infrastructure.db.engine import get_pool_metrics
from app.shared_kernel.infrastructure.db.session import (
    company_read_only_session,
    company_session,
    control_session,
)
from app.shared_kernel.infrastructure.realtime.ws_hub import notification_hub
from app.shared_kernel.infrastructure.security.rate_limiter import security_rate_limiter


class SqlAlchemyIsolationRepository:
    def check_db_ready(self) -> bool:
        with control_session() as conn:
            return int(conn.execute(text("SELECT 1")).scalar_one()) == 1

    def get_db_pool_metrics(self) -> dict[str, Any]:
        return get_pool_metrics()

    def get_redis_status(self) -> dict[str, Any]:
        configured = is_redis_configured()
        connected = ping_redis() if configured else False
        return {
            "configured": configured,
            "connected": connected,
            "rate_limiter_backend": (security_rate_limiter.backend_name if connected else "memory"),
            "cache": cache_service.get_metrics(connected=connected),
            "ws_pubsub": notification_hub.get_pubsub_status(),
        }

    def get_dashboard_stats(self, ctx: CompanyContext) -> dict[str, Any]:
        with company_read_only_session(ctx) as conn:
            branch_count = count_branches(ctx, conn=conn)
            commerce_summary = count_commerce_summary(ctx, conn=conn)
            employee_count = count_employees(ctx, conn=conn)
            journal_count = count_journal_entries(ctx, conn=conn)
            blog_count = count_blog_posts(ctx, conn=conn)
            lookup_record_count = count_lookup_records(ctx, conn=conn)

            return {
                "branch_count": branch_count,
                "category_count": commerce_summary["categories"],
                "product_count": commerce_summary["products"],
                "order_count": commerce_summary["orders"],
                "paid_order_count": commerce_summary["paid_orders"],
                "revenue_cents": commerce_summary["revenue_cents"],
                "employee_count": employee_count,
                "journal_count": journal_count,
                "blog_count": blog_count,
                "lookup_record_count": lookup_record_count,
            }

    def run_isolation_proof(self, ctx: CompanyContext) -> dict[str, Any]:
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
            existing_tables = {
                str(r[0])
                for r in conn.execute(
                    text(
                        "SELECT tablename FROM pg_tables "
                        "WHERE schemaname = :sname AND tablename <> 'alembic_version'"
                    ),
                    {"sname": ctx.schema_name},
                ).all()
            }
            rls_rows = (
                conn.execute(
                    text(
                        "SELECT c.relname AS table_name, c.relrowsecurity AS rls_enabled, "
                        "c.relforcerowsecurity AS rls_forced "
                        "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                        "WHERE n.nspname = :sname AND c.relkind = 'r' "
                        "AND c.relname <> 'alembic_version' "
                        "ORDER BY c.relname"
                    ),
                    {"sname": ctx.schema_name},
                )
                .mappings()
                .all()
            )
            alembic_table_exists = bool(
                conn.execute(
                    text(
                        "SELECT EXISTS ("
                        "SELECT 1 FROM pg_tables "
                        "WHERE schemaname = :sname AND tablename = 'alembic_version'"
                        ")"
                    ),
                    {"sname": ctx.schema_name},
                ).scalar_one()
            )
            alembic_version_isolated = True
            if alembic_table_exists:
                has_alembic_priv = bool(
                    conn.execute(
                        text(
                            "SELECT has_table_privilege("
                            "current_user, :tbl, 'SELECT, INSERT, UPDATE, DELETE')"
                        ),
                        {"tbl": f"{ctx.schema_name}.alembic_version"},
                    ).scalar_one()
                )
                alembic_version_isolated = not has_alembic_priv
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

        rls_table_names = {str(r["table_name"]) for r in rls_rows}
        has_all_core = set(CORE_COMPANY_TABLES).issubset(existing_tables)
        all_forced = (
            has_all_core
            and len(rls_rows) == len(existing_tables)
            and rls_table_names == existing_tables
            and all(bool(r["rls_enabled"]) and bool(r["rls_forced"]) for r in rls_rows)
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
                "alembic_version_isolated": alembic_version_isolated,
                "own_company_visible_branches": own_branches,
                "spoofed_company_visible_branches": spoofed_visible,
                "cross_company_write_blocked": spoofed_write_blocked,
                "passed": (
                    all_forced
                    and alembic_version_isolated
                    and spoofed_visible == 0
                    and spoofed_write_blocked
                ),
            },
        }
