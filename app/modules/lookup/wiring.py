from __future__ import annotations

from app.modules.lookup.application.service import LookupApplicationService
from app.modules.lookup.domain.ports import LookupRepositoryPort
from app.modules.lookup.infrastructure.repository import SqlAlchemyLookupRepository

__all__ = [
    "build_lookup_service",
    "get_lookup_repository_port",
]


def get_lookup_repository_port() -> LookupRepositoryPort:
    return SqlAlchemyLookupRepository()


def build_lookup_service(
    lookup: LookupRepositoryPort | None = None,
) -> LookupApplicationService:
    return LookupApplicationService(
        lookup=lookup if lookup is not None else get_lookup_repository_port()
    )
