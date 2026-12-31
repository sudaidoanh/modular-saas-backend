"""Accounting module tables with FORCE RLS.

Revision ID: mod_accounting_0001
Revises:
Create Date: 2026-01-01 00:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

from app.shared_kernel.domain.constants import ModuleKey
from app.shared_kernel.infrastructure.db.company_ddl import (
    assert_safe_schema_name,
    drop_company_module_tables,
    provision_company_module_schema,
)

revision: str = "mod_accounting_0001"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = ("module_accounting",)
depends_on: str | Sequence[str] | None = None


def _target_schema() -> str:
    raw_schema = op.get_context().version_table_schema
    if not raw_schema:
        raise ValueError("Module migration requires a valid target schema")
    return assert_safe_schema_name(str(raw_schema))


def upgrade() -> None:
    provision_company_module_schema(op.get_bind(), _target_schema(), ModuleKey.ACCOUNTING)


def downgrade() -> None:
    drop_company_module_tables(op.get_bind(), _target_schema(), ModuleKey.ACCOUNTING)
