from __future__ import annotations

from app.modules.inventory.application.service import InventoryApplicationService
from app.modules.inventory.domain.ports import InventoryRepositoryPort
from app.modules.inventory.infrastructure.repository import SqlAlchemyInventoryRepository

__all__ = [
    "build_inventory_service",
    "get_inventory_repository_port",
]


def get_inventory_repository_port() -> InventoryRepositoryPort:
    return SqlAlchemyInventoryRepository()


def build_inventory_service(
    inventory: InventoryRepositoryPort | None = None,
) -> InventoryApplicationService:
    return InventoryApplicationService(
        inventory=inventory if inventory is not None else get_inventory_repository_port()
    )
