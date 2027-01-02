from __future__ import annotations

from app.modules.commerce.application.service import CommerceApplicationService
from app.modules.commerce.domain.ports import CatalogRepositoryPort, OrderRepositoryPort
from app.modules.commerce.infrastructure.catalog_repository import SqlAlchemyCatalogRepository
from app.modules.commerce.infrastructure.order_repository import SqlAlchemyOrderRepository

__all__ = [
    "build_commerce_service",
    "get_catalog_repository_port",
    "get_order_repository_port",
]


def get_catalog_repository_port() -> CatalogRepositoryPort:
    return SqlAlchemyCatalogRepository()


def get_order_repository_port() -> OrderRepositoryPort:
    return SqlAlchemyOrderRepository()


def build_commerce_service(
    catalog: CatalogRepositoryPort | None = None,
    orders: OrderRepositoryPort | None = None,
) -> CommerceApplicationService:
    return CommerceApplicationService(
        catalog=catalog if catalog is not None else get_catalog_repository_port(),
        orders=orders if orders is not None else get_order_repository_port(),
    )
