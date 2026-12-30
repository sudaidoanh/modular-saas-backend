from __future__ import annotations

from typing import Any

from app.modules.inventory.infrastructure.repository import SqlAlchemyInventoryRepository
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext


class InventoryApplicationService:
    def __init__(self, inventory: SqlAlchemyInventoryRepository | None = None) -> None:
        self._inventory = inventory or SqlAlchemyInventoryRepository()

    def list_inventory(
        self,
        ctx: CompanyContext,
        *,
        branch_id: str | None = None,
        product_id: str | None = None,
        q: str | None = None,
    ) -> list[dict[str, Any]]:
        return self._inventory.list_inventory(
            ctx,
            branch_id=branch_id,
            product_id=product_id,
            q=q,
        )

    def list_inventory_paginated(
        self,
        ctx: CompanyContext,
        *,
        branch_id: str | None = None,
        product_id: str | None = None,
        q: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        return self._inventory.list_inventory_paginated(
            ctx,
            branch_id=branch_id,
            product_id=product_id,
            q=q,
            page=page,
            page_size=page_size,
        )

    def upsert_stock(
        self,
        ctx: CompanyContext,
        *,
        branch_id: str,
        product_id: str,
        stock_qty: int,
    ) -> dict[str, Any]:
        return self._inventory.upsert_stock(
            ctx,
            branch_id=branch_id,
            product_id=product_id,
            stock_qty=stock_qty,
        )

    def list_transfers(
        self,
        ctx: CompanyContext,
        *,
        branch_id: str | None = None,
    ) -> list[dict[str, Any]]:
        return self._inventory.list_transfers(ctx, branch_id=branch_id)

    def list_transfers_paginated(
        self,
        ctx: CompanyContext,
        *,
        branch_id: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        return self._inventory.list_transfers_paginated(
            ctx,
            branch_id=branch_id,
            page=page,
            page_size=page_size,
        )

    def transfer_stock(
        self,
        ctx: CompanyContext,
        *,
        product_id: str,
        from_branch_id: str,
        to_branch_id: str,
        quantity: int,
        notes: str,
        principal: AuthPrincipal,
    ) -> dict[str, Any]:
        role = principal.role_for_company(ctx.slug)
        return self._inventory.transfer_stock(
            ctx,
            product_id=product_id,
            from_branch_id=from_branch_id,
            to_branch_id=to_branch_id,
            quantity=quantity,
            notes=notes,
            transferred_by_email=principal.email,
            actor_role=role.value if role else "",
        )
