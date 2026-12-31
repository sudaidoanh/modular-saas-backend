"""Add indexed request_id tracing column to async_jobs module table.

Revision ID: mod_async_jobs_0002
Revises: mod_async_jobs_0001
Create Date: 2026-01-02 00:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

from app.shared_kernel.infrastructure.db.company_ddl import assert_safe_schema_name

revision: str = "mod_async_jobs_0002"
down_revision: str | Sequence[str] | None = "mod_async_jobs_0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _target_schema() -> str:
    raw_schema = op.get_context().version_table_schema
    if not raw_schema:
        raise ValueError("Module migration requires a valid target schema")
    return assert_safe_schema_name(str(raw_schema))


def upgrade() -> None:
    safe = _target_schema()
    op.execute(f"ALTER TABLE {safe}.async_jobs ADD COLUMN IF NOT EXISTS request_id VARCHAR(64)")
    op.execute(
        f"CREATE INDEX IF NOT EXISTS idx_async_jobs_company_request_id "
        f"ON {safe}.async_jobs (company_id, request_id)"
    )


def downgrade() -> None:
    safe = _target_schema()
    op.execute(f"DROP INDEX IF EXISTS {safe}.idx_async_jobs_company_request_id")
    op.execute(f"ALTER TABLE {safe}.async_jobs DROP COLUMN IF EXISTS request_id")
