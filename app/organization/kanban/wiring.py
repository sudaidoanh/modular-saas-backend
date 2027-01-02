from __future__ import annotations

from app.organization.kanban.application.service import TenantKanbanApplicationService
from app.organization.kanban.domain.ports import TenantKanbanRepositoryPort
from app.organization.kanban.infrastructure.repository import SqlAlchemyTenantKanbanRepository
from app.shared_kernel.domain.ports import NotificationHubPort
from app.shared_kernel.wiring import get_notification_hub_port

__all__ = [
    "build_kanban_service",
    "get_kanban_repository_port",
]


def get_kanban_repository_port() -> TenantKanbanRepositoryPort:
    return SqlAlchemyTenantKanbanRepository()


def build_kanban_service(
    repo: TenantKanbanRepositoryPort | None = None,
    *,
    notifications: NotificationHubPort | None = None,
) -> TenantKanbanApplicationService:
    return TenantKanbanApplicationService(
        repo=repo if repo is not None else get_kanban_repository_port(),
        notifications=(notifications if notifications is not None else get_notification_hub_port()),
    )
