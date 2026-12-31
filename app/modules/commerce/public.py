from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import Connection

from app.modules.commerce.infrastructure.catalog_repository import SqlAlchemyCatalogRepository
from app.modules.commerce.infrastructure.order_repository import SqlAlchemyOrderRepository
from app.shared_kernel.domain.constants import PLATFORM_COMMISSION_RATE_BPS, PaymentEventType
from app.shared_kernel.domain.rules import apply_localized_fields
from app.shared_kernel.domain.value_objects import CompanyContext

_PRODUCT_FIELDS: tuple[str, ...] = ("name", "description", "seo_title", "seo_description")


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


def list_public_categories(
    ctx: CompanyContext,
    *,
    conn: Connection | None = None,
) -> list[dict[str, Any]]:
    return SqlAlchemyCatalogRepository().list_categories(ctx, conn=conn)


def list_public_featured_products(
    ctx: CompanyContext,
    *,
    limit: int = 4,
    locale: str | None = None,
    category_slug: str | None = None,
    branch_id: str | None = None,
    conn: Connection | None = None,
) -> list[dict[str, Any]]:
    products, _total = SqlAlchemyCatalogRepository().list_products_paginated(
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
    repo = SqlAlchemyCatalogRepository()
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
    return SqlAlchemyCatalogRepository().list_public_sitemap_products(ctx, conn=conn)


def list_customer_orders_with_items_and_refunds_paginated(
    ctx: CompanyContext,
    *,
    customer_email: str,
    page: int = 1,
    page_size: int = 50,
    conn: Connection | None = None,
) -> tuple[list[dict[str, Any]], int]:
    return SqlAlchemyOrderRepository().list_customer_orders_with_items_and_refunds_paginated(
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
    items, _total = (
        SqlAlchemyOrderRepository().list_customer_orders_with_items_and_refunds_paginated(
            ctx,
            customer_email=customer_email,
            page=1,
            page_size=max(1, min(100, int(limit))),
            conn=conn,
        )
    )
    return items


def count_commerce_summary(
    ctx: CompanyContext,
    *,
    conn: Connection | None = None,
) -> dict[str, int]:
    catalog = SqlAlchemyCatalogRepository().count_catalog_summary(ctx, conn=conn)
    orders = SqlAlchemyOrderRepository().count_order_summary(ctx, conn=conn)
    return {
        "categories": catalog["categories"],
        "products": catalog["products"],
        "orders": orders["orders"],
        "paid_orders": orders["paid_orders"],
        "revenue_cents": orders["revenue_cents"],
    }
