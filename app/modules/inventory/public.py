from __future__ import annotations

from collections.abc import Iterable
from typing import Any
from uuid import UUID

from app.modules.inventory.domain.ports import InventoryRepositoryPort
from app.shared_kernel.domain.ports import TransactionHandle
from app.shared_kernel.domain.value_objects import CompanyContext


def _inventory_repo() -> InventoryRepositoryPort:
    from app.modules.inventory.wiring import get_inventory_repository_port

    return get_inventory_repository_port()


def get_branch_stock_map(
    ctx: CompanyContext,
    *,
    product_ids: Iterable[UUID],
    branch_id: UUID | None = None,
    conn: TransactionHandle | None = None,
) -> dict[UUID, int]:
    return _inventory_repo().get_branch_stock_map(
        ctx,
        product_ids=product_ids,
        branch_id=branch_id,
        conn=conn,
    )


def list_product_branch_stocks(
    ctx: CompanyContext,
    *,
    product_id: UUID,
    conn: TransactionHandle | None = None,
) -> list[dict[str, Any]]:
    return _inventory_repo().list_product_branch_stocks(
        ctx,
        product_id=product_id,
        conn=conn,
    )


def ensure_initial_stock(
    ctx: CompanyContext,
    *,
    product_id: UUID,
    branch_id: UUID,
    stock_qty: int,
    conn: TransactionHandle | None = None,
) -> None:
    _inventory_repo().ensure_initial_stock(
        ctx,
        product_id=product_id,
        branch_id=branch_id,
        stock_qty=stock_qty,
        conn=conn,
    )


def reserve_branch_stock(
    ctx: CompanyContext,
    *,
    branch_id: UUID,
    items: list[tuple[UUID, int]],
    conn: TransactionHandle,
    product_names: dict[UUID, str] | None = None,
) -> dict[UUID, int]:
    return _inventory_repo().reserve_branch_stock(
        ctx,
        branch_id=branch_id,
        items=items,
        conn=conn,
        product_names=product_names,
    )


def restock_branch_items(
    ctx: CompanyContext,
    *,
    branch_id: UUID,
    items: list[tuple[UUID, int]],
    conn: TransactionHandle,
) -> dict[UUID, int]:
    return _inventory_repo().restock_branch_items(
        ctx,
        branch_id=branch_id,
        items=items,
        conn=conn,
    )
