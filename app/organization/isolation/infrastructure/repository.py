from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from sqlalchemy import text

from app.shared_kernel.domain.constants import APP_RUNTIME_ROLE
from app.shared_kernel.domain.value_objects import CompanyContext
from app.shared_kernel.infrastructure.db.company_ddl import CORE_COMPANY_TABLES
from app.shared_kernel.infrastructure.db.session import company_session, control_session


class SqlAlchemyIsolationRepository:
    def check_db_ready(self) -> bool:
        with control_session() as conn:
            return int(conn.execute(text("SELECT 1")).scalar_one()) == 1

    def get_dashboard_stats(self, ctx: CompanyContext) -> dict[str, Any]:
        with company_session(ctx) as conn:
            existing_tables = {
                str(r[0])
                for r in conn.execute(
                    text("SELECT tablename FROM pg_tables WHERE schemaname = :sname"),
                    {"sname": ctx.schema_name},
                ).all()
            }

            branch_count = int(conn.execute(text("SELECT COUNT(*) FROM branches")).scalar_one())
            category_count = (
                int(conn.execute(text("SELECT COUNT(*) FROM categories")).scalar_one())
                if "categories" in existing_tables
                else 0
            )
            product_count = (
                int(conn.execute(text("SELECT COUNT(*) FROM products")).scalar_one())
                if "products" in existing_tables
                else 0
            )
            if "orders" in existing_tables:
                order_stats = (
                    conn.execute(
                        text(
                            """
                            SELECT
                                COUNT(*) AS order_count,
                                COUNT(*) FILTER (
                                    WHERE payment_status IN ('paid', 'partially_refunded')
                                ) AS paid_order_count,
                                COALESCE(
                                    SUM(GREATEST(total_cents - refunded_cents, 0))
                                        FILTER (
                                            WHERE payment_status IN ('paid', 'partially_refunded')
                                        ),
                                    0
                                ) AS revenue_cents
                            FROM orders
                            """
                        )
                    )
                    .mappings()
                    .one()
                )
                order_count = int(order_stats["order_count"])
                paid_order_count = int(order_stats["paid_order_count"])
                revenue_cents = int(order_stats["revenue_cents"])
            else:
                order_count = 0
                paid_order_count = 0
                revenue_cents = 0

            employee_count = (
                int(conn.execute(text("SELECT COUNT(*) FROM employees")).scalar_one())
                if "employees" in existing_tables
                else 0
            )
            journal_count = (
                int(conn.execute(text("SELECT COUNT(*) FROM journal_entries")).scalar_one())
                if "journal_entries" in existing_tables
                else 0
            )
            blog_count = (
                int(conn.execute(text("SELECT COUNT(*) FROM blog_posts")).scalar_one())
                if "blog_posts" in existing_tables
                else 0
            )
            lookup_record_count = (
                int(conn.execute(text("SELECT COUNT(*) FROM lookup_records")).scalar_one())
                if "lookup_records" in existing_tables
                else 0
            )

            return {
                "branch_count": branch_count,
                "category_count": category_count,
                "product_count": product_count,
                "order_count": order_count,
                "paid_order_count": paid_order_count,
                "revenue_cents": revenue_cents,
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
