from __future__ import annotations

from app.organization.isolation.application.service import IsolationApplicationService
from app.organization.isolation.domain.ports import IsolationRepositoryPort
from app.organization.isolation.infrastructure.repository import SqlAlchemyIsolationRepository
from app.shared_kernel.domain.ports import AppSettingsPort
from app.shared_kernel.wiring import get_app_settings_port

__all__ = [
    "build_isolation_service",
    "get_isolation_repository_port",
]


def get_isolation_repository_port() -> IsolationRepositoryPort:
    return SqlAlchemyIsolationRepository()


def build_isolation_service(
    isolation: IsolationRepositoryPort | None = None,
    *,
    settings: AppSettingsPort | None = None,
) -> IsolationApplicationService:
    return IsolationApplicationService(
        isolation=isolation if isolation is not None else get_isolation_repository_port(),
        settings=settings if settings is not None else get_app_settings_port(),
    )
