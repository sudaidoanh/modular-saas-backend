from __future__ import annotations

import re
from typing import Any

from sqlalchemy import Connection, text

from app.shared_kernel.domain.exceptions import TenantIsolationError
from app.shared_kernel.infrastructure.db.company_ddl import assert_safe_schema_name

SAFE_TABLE_RE = re.compile(r"\A[a-z_][a-z0-9_]{0,62}\Z")
_MAX_SAMPLE_ROWS = 100


def _assert_safe_identifier(name: str, kind: str) -> str:
    if not SAFE_TABLE_RE.match(name):
        raise ValueError(f"Unsafe PostgreSQL {kind} identifier: {name!r}")
    return name


def _assert_safe_introspection_schema(schema_name: str) -> str:
    if schema_name == "public":
        return "public"
    return assert_safe_schema_name(schema_name)


def table_exists(conn: Connection, schema_name: str, table_name: str) -> bool:
    """Safely check whether a table exists in a validated schema using to_regclass()."""
    safe_schema = _assert_safe_introspection_schema(schema_name)
    safe_table = _assert_safe_identifier(table_name, "table")
    qualified = f"{safe_schema}.{safe_table}"
    return bool(
        conn.execute(
            text("SELECT to_regclass(:qualified) IS NOT NULL"),
            {"qualified": qualified},
        ).scalar_one()
    )


def is_transaction_read_only(conn: Connection) -> bool:
    """Return True when the current PostgreSQL transaction is READ ONLY."""
    raw = conn.execute(text("SHOW transaction_read_only")).scalar_one()
    return str(raw).strip().lower() == "on"


def sample_table_rows_readonly(
    conn: Connection,
    schema_name: str,
    table_name: str,
    limit: int = 20,
    *,
    order_by: str | None = None,
) -> list[dict[str, Any]]:
    """Safely sample rows from a tenant table inside a verified read-only transaction."""
    safe_schema = assert_safe_schema_name(schema_name)
    safe_table = _assert_safe_identifier(table_name, "table")
    if not is_transaction_read_only(conn):
        raise TenantIsolationError(
            "Fail-closed: sample_table_rows_readonly requires a READ ONLY transaction"
        )
    if not table_exists(conn, safe_schema, safe_table):
        return []

    clamped_limit = max(1, min(int(limit), _MAX_SAMPLE_ROWS))
    order_sql = ""
    if order_by is not None:
        safe_order = _assert_safe_identifier(order_by, "column")
        order_sql = f" ORDER BY {safe_order} DESC NULLS LAST"

    rows = (
        conn.execute(
            text(f"SELECT * FROM {safe_schema}.{safe_table}{order_sql} LIMIT :limit_val"),
            {"limit_val": clamped_limit},
        )
        .mappings()
        .all()
    )
    return [dict(r) for r in rows]


def count_table_rows_readonly(
    conn: Connection,
    schema_name: str,
    table_name: str,
) -> int:
    """Safely count rows in a tenant table inside a verified read-only transaction."""
    safe_schema = assert_safe_schema_name(schema_name)
    safe_table = _assert_safe_identifier(table_name, "table")
    if not is_transaction_read_only(conn):
        raise TenantIsolationError(
            "Fail-closed: count_table_rows_readonly requires a READ ONLY transaction"
        )
    if not table_exists(conn, safe_schema, safe_table):
        return 0
    return int(conn.execute(text(f"SELECT COUNT(*) FROM {safe_schema}.{safe_table}")).scalar_one())
