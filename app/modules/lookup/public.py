from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import Connection

from app.modules.lookup.infrastructure.repository import SqlAlchemyLookupRepository
from app.shared_kernel.domain.constants import PaymentEventType
from app.shared_kernel.domain.value_objects import CompanyContext


def unlock_lookup_order_from_webhook(
    ctx: CompanyContext,
    lookup_order_id: UUID,
    *,
    event_type: str = PaymentEventType.SUCCEEDED.value,
    conn: Connection | None = None,
) -> dict[str, Any]:
    return SqlAlchemyLookupRepository().unlock_lookup_order_from_webhook(
        ctx,
        lookup_order_id,
        event_type=event_type,
        conn=conn,
    )
