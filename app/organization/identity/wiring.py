from __future__ import annotations

from app.organization.identity.application.service import IdentityApplicationService
from app.organization.identity.domain.ports import IdentityRepositoryPort
from app.organization.identity.infrastructure.repository import SqlAlchemyIdentityRepository
from app.shared_kernel.domain.ports import AppSettingsPort, NotificationHubPort, RateLimiterPort
from app.shared_kernel.wiring import (
    get_app_settings_port,
    get_notification_hub_port,
    get_rate_limiter_port,
)

__all__ = [
    "build_identity_service",
    "get_identity_repository_port",
]


def get_identity_repository_port() -> IdentityRepositoryPort:
    return SqlAlchemyIdentityRepository()


def build_identity_service(
    identity: IdentityRepositoryPort | None = None,
    *,
    rate_limiter: RateLimiterPort | None = None,
    settings: AppSettingsPort | None = None,
    notifications: NotificationHubPort | None = None,
) -> IdentityApplicationService:
    return IdentityApplicationService(
        identity=identity if identity is not None else get_identity_repository_port(),
        rate_limiter=rate_limiter if rate_limiter is not None else get_rate_limiter_port(),
        settings=settings if settings is not None else get_app_settings_port(),
        notifications=(notifications if notifications is not None else get_notification_hub_port()),
    )
