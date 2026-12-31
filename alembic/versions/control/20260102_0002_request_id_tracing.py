"""Add indexed request_id tracing column to control-plane webhook and idempotency tables.

Revision ID: ctrl_0002
Revises: ctrl_0001
Create Date: 2026-01-02 00:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "ctrl_0002"
down_revision: str | Sequence[str] | None = "ctrl_0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE public.payment_webhook_events ADD COLUMN IF NOT EXISTS request_id VARCHAR(64)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_payment_webhook_events_request_id "
        "ON public.payment_webhook_events (request_id)"
    )
    op.execute(
        "ALTER TABLE public.platform_idempotency_keys "
        "ADD COLUMN IF NOT EXISTS request_id VARCHAR(64)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_platform_idempotency_keys_request_id "
        "ON public.platform_idempotency_keys (request_id)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS public.idx_platform_idempotency_keys_request_id")
    op.execute("ALTER TABLE public.platform_idempotency_keys DROP COLUMN IF EXISTS request_id")
    op.execute("DROP INDEX IF EXISTS public.idx_payment_webhook_events_request_id")
    op.execute("ALTER TABLE public.payment_webhook_events DROP COLUMN IF EXISTS request_id")
