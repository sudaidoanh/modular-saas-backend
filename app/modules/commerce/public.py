from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import Connection

from app.modules.commerce.infrastructure.order_repository import SqlAlchemyOrderRepository
from app.shared_kernel.domain.constants import PLATFORM_COMMISSION_RATE_BPS, PaymentEventType
from app.shared_kernel.domain.value_objects import CompanyContext


def mark_order_paid_from_webhook(
    ctx: CompanyContext,
    order_id: UUID,
    *,
    commission_rate_bps: int = PLATFORM_COMMISSION_RATE_BPS,
    conn: Connection | None = None,
) -> dict[str, Any]:
    return SqlAlchemyOrderRepository().settle_order_from_webhook(
        ctx,
        order_id,
        event_type=PaymentEventType.SUCCEEDED.value,
        commission_rate_bps=commission_rate_bps,
        conn=conn,
    )


def settle_order_from_webhook(
    ctx: CompanyContext,
    order_id: UUID,
    *,
    event_type: str,
    commission_rate_bps: int = PLATFORM_COMMISSION_RATE_BPS,
    conn: Connection | None = None,
) -> dict[str, Any]:
    return SqlAlchemyOrderRepository().settle_order_from_webhook(
        ctx,
        order_id,
        event_type=event_type,
        commission_rate_bps=commission_rate_bps,
        conn=conn,
    )


def aggregate_orders_for_billing(
    ctx: CompanyContext,
    *,
    period_start: datetime,
    period_end: datetime,
    conn: Connection | None = None,
) -> dict[str, Any]:
    return SqlAlchemyOrderRepository().aggregate_orders_for_billing(
        ctx,
        period_start=period_start,
        period_end=period_end,
        conn=conn,
    )
