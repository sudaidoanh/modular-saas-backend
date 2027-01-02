from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import Any, Protocol
from uuid import UUID

from app.shared_kernel.domain.constants import PLATFORM_COMMISSION_RATE_BPS
from app.shared_kernel.domain.ports import TransactionHandle
from app.shared_kernel.domain.value_objects import CompanyContext


class CatalogRepositoryPort(Protocol):
    def list_categories(
        self,
        ctx: CompanyContext,
        *,
        conn: TransactionHandle | None = None,
    ) -> list[dict[str, Any]]: ...

    def list_categories_paginated(
        self,
        ctx: CompanyContext,
        *,
        q: str | None = None,
        is_visible: bool | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]: ...

    def get_category(self, ctx: CompanyContext, category_id: UUID) -> dict[str, Any]: ...

    def create_category(self, ctx: CompanyContext, data: dict[str, Any]) -> dict[str, Any]: ...

    def update_category(
        self, ctx: CompanyContext, category_id: UUID, data: dict[str, Any]
    ) -> dict[str, Any]: ...

    def delete_category(self, ctx: CompanyContext, category_id: UUID) -> None: ...

    def get_product(self, ctx: CompanyContext, product_id: UUID) -> dict[str, Any]: ...

    def list_products(
        self,
        ctx: CompanyContext,
        category_slug: str | None = None,
        branch_id: str | None = None,
        *,
        conn: TransactionHandle | None = None,
    ) -> list[dict[str, Any]]: ...

    def list_products_paginated(
        self,
        ctx: CompanyContext,
        category_slug: str | None = None,
        category_id: str | None = None,
        branch_id: str | None = None,
        q: str | None = None,
        active_only: bool = False,
        page: int = 1,
        page_size: int = 50,
        *,
        conn: TransactionHandle | None = None,
    ) -> tuple[list[dict[str, Any]], int]: ...

    def get_public_product_by_sku(
        self, ctx: CompanyContext, sku: str
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]: ...

    def get_product_branch_id(self, ctx: CompanyContext, product_id: UUID) -> str | None: ...

    def create_product(self, ctx: CompanyContext, data: dict[str, Any]) -> dict[str, Any]: ...

    def update_product(
        self, ctx: CompanyContext, product_id: UUID, data: dict[str, Any]
    ) -> dict[str, Any]: ...

    def delete_product(self, ctx: CompanyContext, product_id: UUID) -> None: ...

    def list_public_sitemap_products(
        self,
        ctx: CompanyContext,
        *,
        conn: TransactionHandle | None = None,
    ) -> list[dict[str, Any]]: ...

    def count_catalog_summary(
        self,
        ctx: CompanyContext,
        *,
        conn: TransactionHandle | None = None,
    ) -> dict[str, int]: ...

    def get_product_by_id(
        self,
        ctx: CompanyContext,
        product_id: UUID,
        *,
        conn: TransactionHandle | None = None,
    ) -> dict[str, Any] | None: ...

    def get_products_by_ids(
        self,
        ctx: CompanyContext,
        product_ids: Iterable[UUID],
        *,
        conn: TransactionHandle | None = None,
    ) -> dict[UUID, dict[str, Any]]: ...

    def list_active_products_brief(
        self,
        ctx: CompanyContext,
        *,
        conn: TransactionHandle | None = None,
    ) -> list[dict[str, Any]]: ...

    def sync_product_total_stock(
        self,
        ctx: CompanyContext,
        *,
        product_id: UUID,
        total_stock_qty: int,
        conn: TransactionHandle,
    ) -> None: ...

    def search_product_ids(
        self,
        ctx: CompanyContext,
        *,
        q: str,
        conn: TransactionHandle | None = None,
    ) -> list[UUID]: ...

    def bulk_upsert_products_from_csv(
        self,
        ctx: CompanyContext,
        *,
        rows: list[dict[str, Any]],
        actor_email: str,
        conn: TransactionHandle | None = None,
    ) -> dict[str, int]: ...


class OrderRepositoryPort(Protocol):
    def create_order(
        self,
        ctx: CompanyContext,
        branch_id: str | None,
        customer_name: str,
        customer_email: str,
        items: list[dict[str, Any]],
    ) -> dict[str, Any]: ...

    def list_orders_paginated(
        self,
        ctx: CompanyContext,
        branch_id: str | None = None,
        q: str | None = None,
        status: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]: ...

    def get_order_detail(self, ctx: CompanyContext, order_id: UUID) -> dict[str, Any]: ...

    def get_order_branch_id(self, ctx: CompanyContext, order_id: UUID) -> str: ...

    def update_order_status(
        self,
        ctx: CompanyContext,
        order_id: UUID,
        status: str,
        notes: str | None = None,
        expected_version: int | None = None,
    ) -> dict[str, Any]: ...

    def list_order_refunds(self, ctx: CompanyContext, order_id: UUID) -> list[dict[str, Any]]: ...

    def refund_order(
        self,
        ctx: CompanyContext,
        order_id: UUID,
        amount_cents: int,
        reason: str,
        restock_items: bool,
        refunded_by_email: str,
        actor_role: str = "",
    ) -> dict[str, Any]: ...

    def settle_order_from_webhook(
        self,
        ctx: CompanyContext,
        order_id: UUID,
        *,
        event_type: str,
        commission_rate_bps: int = PLATFORM_COMMISSION_RATE_BPS,
        conn: TransactionHandle | None = None,
    ) -> dict[str, Any]: ...

    def aggregate_orders_for_billing(
        self,
        ctx: CompanyContext,
        *,
        period_start: datetime,
        period_end: datetime,
        conn: TransactionHandle | None = None,
    ) -> dict[str, Any]: ...

    def list_customer_orders_with_items_and_refunds_paginated(
        self,
        ctx: CompanyContext,
        *,
        customer_email: str,
        page: int = 1,
        page_size: int = 50,
        conn: TransactionHandle | None = None,
    ) -> tuple[list[dict[str, Any]], int]: ...

    def count_order_summary(
        self,
        ctx: CompanyContext,
        *,
        conn: TransactionHandle | None = None,
    ) -> dict[str, int]: ...

    def export_orders_rows(
        self,
        ctx: CompanyContext,
        *,
        conn: TransactionHandle | None = None,
    ) -> list[dict[str, Any]]: ...
