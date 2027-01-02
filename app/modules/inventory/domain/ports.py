from __future__ import annotations

from collections.abc import Iterable
from typing import Any, Protocol
from uuid import UUID

from app.shared_kernel.domain.ports import TransactionHandle
from app.shared_kernel.domain.value_objects import CompanyContext


class InventoryRepositoryPort(Protocol):
    def list_inventory(
        self,
        ctx: CompanyContext,
        branch_id: str | None = None,
        product_id: str | None = None,
        q: str | None = None,
    ) -> list[dict[str, Any]]: ...

    def list_inventory_paginated(
        self,
        ctx: CompanyContext,
        *,
        branch_id: str | None = None,
        product_id: str | None = None,
        q: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]: ...

    def upsert_stock(
        self,
        ctx: CompanyContext,
        branch_id: str,
        product_id: str,
        stock_qty: int,
    ) -> dict[str, Any]: ...

    def list_transfers(
        self,
        ctx: CompanyContext,
        branch_id: str | None = None,
    ) -> list[dict[str, Any]]: ...

    def list_transfers_paginated(
        self,
        ctx: CompanyContext,
        *,
        branch_id: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]: ...

    def transfer_stock(
        self,
        ctx: CompanyContext,
        product_id: str,
        from_branch_id: str,
        to_branch_id: str,
        quantity: int,
        notes: str,
        transferred_by_email: str,
        actor_role: str = "",
    ) -> dict[str, Any]: ...

    def get_branch_stock_map(
        self,
        ctx: CompanyContext,
        *,
        product_ids: Iterable[UUID],
        branch_id: UUID | None = None,
        conn: TransactionHandle | None = None,
    ) -> dict[UUID, int]: ...

    def list_product_branch_stocks(
        self,
        ctx: CompanyContext,
        *,
        product_id: UUID,
        conn: TransactionHandle | None = None,
    ) -> list[dict[str, Any]]: ...

    def ensure_initial_stock(
        self,
        ctx: CompanyContext,
        *,
        product_id: UUID,
        branch_id: UUID,
        stock_qty: int,
        conn: TransactionHandle | None = None,
    ) -> None: ...

    def reserve_branch_stock(
        self,
        ctx: CompanyContext,
        *,
        branch_id: UUID,
        items: list[tuple[UUID, int]],
        conn: TransactionHandle,
        product_names: dict[UUID, str] | None = None,
    ) -> dict[UUID, int]: ...

    def restock_branch_items(
        self,
        ctx: CompanyContext,
        *,
        branch_id: UUID,
        items: list[tuple[UUID, int]],
        conn: TransactionHandle,
    ) -> dict[UUID, int]: ...
