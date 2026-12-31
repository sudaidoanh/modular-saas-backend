"""Add indexed request_id tracing column to company core audit, outbox, ledger & idempotency tables.

Revision ID: comp_0002
Revises: comp_0001
Create Date: 2026-01-02 00:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

from app.shared_kernel.infrastructure.db.company_ddl import assert_safe_schema_name

revision: str = "comp_0002"
down_revision: str | Sequence[str] | None = "comp_0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _target_schema() -> str:
    raw_schema = op.get_context().version_table_schema
    if not raw_schema:
        raise ValueError("Company core migration requires a valid target schema")
    return assert_safe_schema_name(str(raw_schema))


def upgrade() -> None:
    safe = _target_schema()
    for table in ("audit_logs", "outbox_events", "payment_ledger", "idempotency_keys"):
        op.execute(f"ALTER TABLE {safe}.{table} ADD COLUMN IF NOT EXISTS request_id VARCHAR(64)")
        op.execute(
            f"CREATE INDEX IF NOT EXISTS idx_{table}_company_request_id "
            f"ON {safe}.{table} (company_id, request_id)"
        )


def downgrade() -> None:
    safe = _target_schema()
    for table in reversed(("audit_logs", "outbox_events", "payment_ledger", "idempotency_keys")):
        op.execute(f"DROP INDEX IF EXISTS {safe}.idx_{table}_company_request_id")
        op.execute(f"ALTER TABLE {safe}.{table} DROP COLUMN IF EXISTS request_id")
