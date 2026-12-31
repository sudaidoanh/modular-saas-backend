"""Control-plane public schema baseline.

Revision ID: ctrl_0001
Revises:
Create Date: 2026-01-01 00:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op
from sqlalchemy import text

from app.shared_kernel.infrastructure.db.control_ddl import ensure_control_plane_tables

revision: str = "ctrl_0001"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = ("control",)
depends_on: str | Sequence[str] | None = None

_CONTROL_TABLES_REVERSE_ORDER: tuple[str, ...] = (
    "support_ticket_messages",
    "support_tickets",
    "platform_messages",
    "schema_migration_history",
    "platform_idempotency_keys",
    "customer_otp_codes",
    "payment_webhook_events",
    "company_memberships",
    "users",
    "commission_accruals",
    "monthly_commission_invoices",
    "company_module_subscriptions",
    "company_subscriptions",
    "companies",
    "module_catalog",
    "plans",
)


def upgrade() -> None:
    ensure_control_plane_tables(op.get_bind())


def downgrade() -> None:
    conn = op.get_bind()
    for table in _CONTROL_TABLES_REVERSE_ORDER:
        conn.execute(text(f"DROP TABLE IF EXISTS public.{table} CASCADE"))
