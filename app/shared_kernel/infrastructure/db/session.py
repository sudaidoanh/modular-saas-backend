from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import Connection, text

from app.shared_kernel.domain.constants import APP_RUNTIME_ROLE
from app.shared_kernel.domain.exceptions import TenantIsolationError
from app.shared_kernel.domain.value_objects import CompanyContext
from app.shared_kernel.infrastructure.db.company_ddl import assert_safe_schema_name
from app.shared_kernel.infrastructure.db.engine import get_admin_engine, get_app_engine


@contextmanager
def admin_transaction() -> Iterator[Connection]:
    """Control-plane & DDL transaction (msb_admin). Never use for runtime company queries."""
    with get_admin_engine().begin() as conn:
        yield conn


@contextmanager
def control_session() -> Iterator[Connection]:
    """Public schema transaction using restricted app_runtime role."""
    with get_app_engine().begin() as conn:
        conn.execute(text("SET LOCAL search_path TO public"))
        yield conn


@contextmanager
def company_session(company_ctx: CompanyContext) -> Iterator[Connection]:
    """Fail-closed 3-layer isolated company transaction (schema-per-company + FORCE RLS)."""
    safe_schema = assert_safe_schema_name(company_ctx.schema_name)

    with get_app_engine().begin() as conn:
        conn.execute(text(f"SET LOCAL search_path TO {safe_schema}, public"))
        conn.execute(
            text("SELECT set_config('app.current_company_id', :cid, true)"),
            {"cid": str(company_ctx.company_id)},
        )

        row = conn.execute(
            text(
                "SELECT current_user, current_setting('search_path'), "
                "current_setting('app.current_company_id', true)"
            )
        ).one()
        db_user, active_path, active_cid = str(row[0]), str(row[1]), str(row[2])
        first_schema = active_path.split(",")[0].strip().strip('"')

        if db_user != APP_RUNTIME_ROLE:
            raise TenantIsolationError(
                f"Fail-closed: expected role {APP_RUNTIME_ROLE}, got {db_user}"
            )
        if first_schema != safe_schema:
            raise TenantIsolationError(
                f"Fail-closed: search_path mismatch ({active_path} != {safe_schema})"
            )
        if active_cid != str(company_ctx.company_id):
            raise TenantIsolationError(
                f"Fail-closed: app.current_company_id mismatch ({active_cid})"
            )

        yield conn
