from __future__ import annotations

from app.organization.customer_portal.application.service import CustomerPortalApplicationService
from app.organization.customer_portal.domain.ports import CustomerPortalRepositoryPort
from app.organization.customer_portal.infrastructure.repository import (
    SqlAlchemyCustomerPortalRepository,
)
from app.shared_kernel import wiring as sk
from app.shared_kernel.domain import ports

__all__ = [
    "build_customer_portal_service",
    "get_customer_portal_repository_port",
]


def get_customer_portal_repository_port() -> CustomerPortalRepositoryPort:
    return SqlAlchemyCustomerPortalRepository()


def build_customer_portal_service(
    repo: CustomerPortalRepositoryPort | None = None,
    *,
    mail: ports.MailPort | None = None,
    rate_limiter: ports.RateLimiterPort | None = None,
    tokens: ports.TokenServicePort | None = None,
    settings: ports.AppSettingsPort | None = None,
) -> CustomerPortalApplicationService:
    return CustomerPortalApplicationService(
        repo=repo if repo is not None else get_customer_portal_repository_port(),
        mail=mail if mail is not None else sk.get_mail_port(),
        rate_limiter=rate_limiter if rate_limiter is not None else sk.get_rate_limiter_port(),
        tokens=tokens if tokens is not None else sk.get_token_service_port(),
        settings=settings if settings is not None else sk.get_app_settings_port(),
    )
