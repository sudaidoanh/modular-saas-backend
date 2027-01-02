from __future__ import annotations

from app.organization.maintenance.application.service import MaintenanceApplicationService
from app.organization.maintenance.domain.ports import MaintenanceRepositoryPort
from app.organization.maintenance.infrastructure.repository import SqlAlchemyMaintenanceRepository
from app.shared_kernel.domain.ports import NotificationHubPort
from app.shared_kernel.wiring import get_notification_hub_port

__all__ = [
    "build_maintenance_service",
    "get_maintenance_repository_port",
]


def get_maintenance_repository_port() -> MaintenanceRepositoryPort:
    return SqlAlchemyMaintenanceRepository()


def build_maintenance_service(
    repo: MaintenanceRepositoryPort | None = None,
    *,
    notifications: NotificationHubPort | None = None,
) -> MaintenanceApplicationService:
    return MaintenanceApplicationService(
        repo=repo if repo is not None else get_maintenance_repository_port(),
        notifications=(notifications if notifications is not None else get_notification_hub_port()),
    )
