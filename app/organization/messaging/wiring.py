from __future__ import annotations

from app.organization.messaging.application.service import TenantMessagingApplicationService
from app.organization.messaging.domain.ports import MessagingRepositoryPort
from app.organization.messaging.infrastructure.repository import (
    SqlAlchemyTenantMessagingRepository,
)
from app.shared_kernel.domain.ports import NotificationHubPort
from app.shared_kernel.wiring import get_notification_hub_port

__all__ = [
    "build_messaging_service",
    "get_messaging_repository_port",
]


def get_messaging_repository_port() -> MessagingRepositoryPort:
    return SqlAlchemyTenantMessagingRepository()


def build_messaging_service(
    repo: MessagingRepositoryPort | None = None,
    *,
    notifications: NotificationHubPort | None = None,
) -> TenantMessagingApplicationService:
    return TenantMessagingApplicationService(
        repo=repo if repo is not None else get_messaging_repository_port(),
        notifications=(notifications if notifications is not None else get_notification_hub_port()),
    )
