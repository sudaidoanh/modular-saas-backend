from __future__ import annotations

from typing import Any
from uuid import UUID

from app.modules.lookup.domain.ports import LookupRepositoryPort
from app.shared_kernel.domain.constants import PaymentEventType
from app.shared_kernel.domain.ports import TransactionHandle
from app.shared_kernel.domain.rules import apply_localized_fields
from app.shared_kernel.domain.value_objects import CompanyContext

_LOOKUP_FIELDS: tuple[str, ...] = ("subject_name", "summary", "description")


def _lookup_repo() -> LookupRepositoryPort:
    from app.modules.lookup.wiring import get_lookup_repository_port

    return get_lookup_repository_port()


def unlock_lookup_order_from_webhook(
    ctx: CompanyContext,
    lookup_order_id: UUID,
    *,
    event_type: str = PaymentEventType.SUCCEEDED.value,
    conn: TransactionHandle | None = None,
) -> dict[str, Any]:
    return _lookup_repo().unlock_lookup_order_from_webhook(
        ctx,
        lookup_order_id,
        event_type=event_type,
        conn=conn,
    )


def list_public_lookup_records_brief(
    ctx: CompanyContext,
    *,
    limit: int = 3,
    locale: str | None = None,
    conn: TransactionHandle | None = None,
) -> list[dict[str, Any]]:
    items, _total = _lookup_repo().list_public_previews_paginated(
        ctx,
        page=1,
        page_size=max(1, min(50, int(limit))),
        conn=conn,
    )
    if locale:
        return [apply_localized_fields(r, locale, _LOOKUP_FIELDS) for r in items]
    return items


def list_public_lookup_records_for_portal(
    ctx: CompanyContext,
    *,
    limit: int | None = None,
    conn: TransactionHandle | None = None,
) -> tuple[list[dict[str, Any]], int]:
    repo = _lookup_repo()
    if limit is not None:
        return repo.list_public_previews_paginated(
            ctx,
            page=1,
            page_size=max(1, min(24, int(limit))),
            conn=conn,
        )
    items = repo.list_public_previews(ctx, conn=conn)
    return items, len(items)


def list_customer_lookup_orders_paginated(
    ctx: CompanyContext,
    *,
    requester_email: str,
    page: int = 1,
    page_size: int = 50,
    conn: TransactionHandle | None = None,
) -> tuple[list[dict[str, Any]], int]:
    return _lookup_repo().list_customer_lookup_orders_paginated(
        ctx,
        requester_email=requester_email,
        page=page,
        page_size=page_size,
        conn=conn,
    )


def list_customer_lookup_orders(
    ctx: CompanyContext,
    *,
    requester_email: str,
    limit: int = 50,
    conn: TransactionHandle | None = None,
) -> list[dict[str, Any]]:
    items, _total = _lookup_repo().list_customer_lookup_orders_paginated(
        ctx,
        requester_email=requester_email,
        page=1,
        page_size=max(1, min(100, int(limit))),
        conn=conn,
    )
    return items


def count_lookup_records(
    ctx: CompanyContext,
    *,
    conn: TransactionHandle | None = None,
) -> int:
    return _lookup_repo().count_records(ctx, conn=conn)
