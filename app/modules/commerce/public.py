from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import TYPE_CHECKING, Any
from uuid import UUID

from sqlalchemy import Connection

from app.shared_kernel.domain.constants import PLATFORM_COMMISSION_RATE_BPS, PaymentEventType
from app.shared_kernel.domain.rules import apply_localized_fields
from app.shared_kernel.domain.value_objects import CompanyContext

if TYPE_CHECKING:
    from app.modules.commerce.infrastructure.catalog_repository import SqlAlchemyCatalogRepository
    from app.modules.commerce.infrastructure.order_repository import SqlAlchemyOrderRepository

_PRODUCT_FIELDS: tuple[str, ...] = ("name", "description", "seo_title", "seo_description")


def _catalog_repo() -> SqlAlchemyCatalogRepository:
    from app.modules.commerce.infrastructure.catalog_repository import SqlAlchemyCatalogRepository

    return SqlAlchemyCatalogRepository()


def _order_repo() -> SqlAlchemyOrderRepository:
    from app.modules.commerce.infrastructure.order_repository import SqlAlchemyOrderRepository

    return SqlAlchemyOrderRepository()


def mark_order_paid_from_webhook(
    ctx: CompanyContext,
    order_id: UUID,
    *,
    commission_rate_bps: int = PLATFORM_COMMISSION_RATE_BPS,
    conn: Connection | None = None,
) -> dict[str, Any]:
    return _order_repo().settle_order_from_webhook(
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
    return _order_repo().settle_order_from_webhook(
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
    return _order_repo().aggregate_orders_for_billing(
        ctx,
        period_start=period_start,
        period_end=period_end,
        conn=conn,
    )


def list_public_categories(
    ctx: CompanyContext,
    *,
    conn: Connection | None = None,
) -> list[dict[str, Any]]:
    return _catalog_repo().list_categories(ctx, conn=conn)


def list_public_featured_products(
    ctx: CompanyContext,
    *,
    limit: int = 4,
    locale: str | None = None,
    category_slug: str | None = None,
    branch_id: str | None = None,
    conn: Connection | None = None,
) -> list[dict[str, Any]]:
    products, _total = _catalog_repo().list_products_paginated(
        ctx,
        category_slug=category_slug,
        branch_id=branch_id,
        active_only=True,
        page=1,
        page_size=max(1, min(50, int(limit))),
        conn=conn,
    )
    if locale:
        return [apply_localized_fields(p, locale, _PRODUCT_FIELDS) for p in products]
    return products


def list_public_products_for_portal(
    ctx: CompanyContext,
    *,
    category_slug: str | None = None,
    branch_id: str | None = None,
    active_only: bool = False,
    limit: int | None = None,
    conn: Connection | None = None,
) -> tuple[list[dict[str, Any]], int]:
    repo = _catalog_repo()
    if limit is not None:
        return repo.list_products_paginated(
            ctx,
            category_slug=category_slug,
            branch_id=branch_id,
            active_only=active_only,
            page=1,
            page_size=max(1, min(24, int(limit))),
            conn=conn,
        )
    products = repo.list_products(
        ctx,
        category_slug=category_slug,
        branch_id=branch_id,
        conn=conn,
    )
    if active_only:
        products = [p for p in products if p.get("is_active", True) is True]
    return products, len(products)


def list_public_sitemap_products(
    ctx: CompanyContext,
    *,
    conn: Connection | None = None,
) -> list[dict[str, Any]]:
    return _catalog_repo().list_public_sitemap_products(ctx, conn=conn)


def list_customer_orders_with_items_and_refunds_paginated(
    ctx: CompanyContext,
    *,
    customer_email: str,
    page: int = 1,
    page_size: int = 50,
    conn: Connection | None = None,
) -> tuple[list[dict[str, Any]], int]:
    return _order_repo().list_customer_orders_with_items_and_refunds_paginated(
        ctx,
        customer_email=customer_email,
        page=page,
        page_size=page_size,
        conn=conn,
    )


def list_customer_orders_with_items_and_refunds(
    ctx: CompanyContext,
    *,
    customer_email: str,
    limit: int = 50,
    conn: Connection | None = None,
) -> list[dict[str, Any]]:
    items, _total = _order_repo().list_customer_orders_with_items_and_refunds_paginated(
        ctx,
        customer_email=customer_email,
        page=1,
        page_size=max(1, min(100, int(limit))),
        conn=conn,
    )
    return items


def count_commerce_summary(
    ctx: CompanyContext,
    *,
    conn: Connection | None = None,
) -> dict[str, int]:
    catalog = _catalog_repo().count_catalog_summary(ctx, conn=conn)
    orders = _order_repo().count_order_summary(ctx, conn=conn)
    return {
        "categories": catalog["categories"],
        "products": catalog["products"],
        "orders": orders["orders"],
        "paid_orders": orders["paid_orders"],
        "revenue_cents": orders["revenue_cents"],
    }


def get_product_by_id(
    ctx: CompanyContext,
    product_id: UUID,
    *,
    conn: Connection | None = None,
) -> dict[str, Any] | None:
    return _catalog_repo().get_product_by_id(ctx, product_id, conn=conn)


def get_products_by_ids(
    ctx: CompanyContext,
    product_ids: Iterable[UUID],
    *,
    conn: Connection | None = None,
) -> dict[UUID, dict[str, Any]]:
    return _catalog_repo().get_products_by_ids(ctx, product_ids, conn=conn)


def list_active_products_brief(
    ctx: CompanyContext,
    *,
    conn: Connection | None = None,
) -> list[dict[str, Any]]:
    return _catalog_repo().list_active_products_brief(ctx, conn=conn)


def search_product_ids(
    ctx: CompanyContext,
    *,
    q: str,
    conn: Connection | None = None,
) -> list[UUID]:
    return _catalog_repo().search_product_ids(ctx, q=q, conn=conn)


def sync_product_total_stock(
    ctx: CompanyContext,
    *,
    product_id: UUID,
    total_stock_qty: int,
    conn: Connection,
) -> None:
    _catalog_repo().sync_product_total_stock(
        ctx,
        product_id=product_id,
        total_stock_qty=total_stock_qty,
        conn=conn,
    )


def bulk_upsert_products_from_csv(
    ctx: CompanyContext,
    *,
    rows: list[dict[str, Any]],
    actor_email: str,
    conn: Connection | None = None,
) -> dict[str, int]:
    return _catalog_repo().bulk_upsert_products_from_csv(
        ctx,
        rows=rows,
        actor_email=actor_email,
        conn=conn,
    )


def export_orders_rows(
    ctx: CompanyContext,
    *,
    conn: Connection | None = None,
) -> list[dict[str, Any]]:
    return _order_repo().export_orders_rows(ctx, conn=conn)
