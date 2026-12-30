from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from sqlalchemy import text

from app.shared_kernel.domain.constants import APP_RUNTIME_ROLE, COMPANY_TABLES
from app.shared_kernel.domain.value_objects import CompanyContext
from app.shared_kernel.infrastructure.db.session import company_session, control_session


class SqlAlchemyIsolationRepository:
    def check_db_ready(self) -> bool:
        with control_session() as conn:
            return int(conn.execute(text("SELECT 1")).scalar_one()) == 1

    def get_dashboard_stats(self, ctx: CompanyContext) -> dict[str, Any]:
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
            return dict(stats)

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
