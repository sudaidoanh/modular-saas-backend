"""Company core schema baseline with FORCE RLS.

Revision ID: comp_0001
Revises:
Create Date: 2026-01-01 00:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op
from sqlalchemy import text

from app.shared_kernel.infrastructure.db.company_ddl import (
    CORE_COMPANY_TABLES,
    assert_safe_schema_name,
    provision_company_core_schema,
)

revision: str = "comp_0001"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = ("company",)
depends_on: str | Sequence[str] | None = None


def _target_schema() -> str:
    raw_schema = op.get_context().version_table_schema
    if not raw_schema:
        raise ValueError("Company core migration requires a valid target schema")
    return assert_safe_schema_name(str(raw_schema))


def upgrade() -> None:
    target_schema = _target_schema()
    provision_company_core_schema(op.get_bind(), target_schema)


def downgrade() -> None:
    target_schema = _target_schema()
    conn = op.get_bind()
    for table in reversed(CORE_COMPANY_TABLES):
        conn.execute(text(f"DROP TABLE IF EXISTS {target_schema}.{table} CASCADE"))
