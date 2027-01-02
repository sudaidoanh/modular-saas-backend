from __future__ import annotations

from app.platform.support.application.service import PlatformSupportApplicationService
from app.platform.support.domain.ports import PlatformSupportRepositoryPort
from app.platform.support.infrastructure.repository import SqlAlchemyPlatformSupportRepository
from app.shared_kernel import wiring as sk
from app.shared_kernel.domain import ports

__all__ = [
    "build_platform_support_service",
    "get_platform_support_repository_port",
]


def get_platform_support_repository_port() -> PlatformSupportRepositoryPort:
    return SqlAlchemyPlatformSupportRepository()


def build_platform_support_service(
    repo: PlatformSupportRepositoryPort | None = None,
    *,
    notification_hub: ports.NotificationHubPort | None = None,
) -> PlatformSupportApplicationService:
    return PlatformSupportApplicationService(
        repo=repo if repo is not None else get_platform_support_repository_port(),
        notification_hub=(
            notification_hub if notification_hub is not None else sk.get_notification_hub_port()
        ),
    )
