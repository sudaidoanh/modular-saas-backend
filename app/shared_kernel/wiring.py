from __future__ import annotations

from app.shared_kernel.domain import ports
from app.shared_kernel.infrastructure.cache.cache_service import cache_service
from app.shared_kernel.infrastructure.cloud.factory import build_cloud_services
from app.shared_kernel.infrastructure.config import get_settings
from app.shared_kernel.infrastructure.db.migration_adapter import MigrationRunnerAdapter
from app.shared_kernel.infrastructure.mail.smtp_mail import SmtpMailAdapter
from app.shared_kernel.infrastructure.observability.context_adapter import RequestContextAdapter
from app.shared_kernel.infrastructure.payment.sandbox_gateway import SandboxPaymentGateway
from app.shared_kernel.infrastructure.realtime.dynamic_outbox_queue import dynamic_outbox_queue
from app.shared_kernel.infrastructure.realtime.ws_hub import notification_hub
from app.shared_kernel.infrastructure.security import principal_repository
from app.shared_kernel.infrastructure.security.rate_limiter import security_rate_limiter
from app.shared_kernel.infrastructure.security.token_adapter import JwtTokenServiceAdapter

__all__ = [
    "get_app_settings_port",
    "get_cache_service_port",
    "get_cloud_services_port",
    "get_mail_port",
    "get_migration_runner_port",
    "get_notification_hub_port",
    "get_outbox_queue_metrics_port",
    "get_payment_gateway_port",
    "get_principal_repository_port",
    "get_rate_limiter_port",
    "get_request_context_port",
    "get_token_service_port",
]


def get_notification_hub_port() -> ports.NotificationHubPort:
    return notification_hub


def get_request_context_port() -> ports.RequestContextPort:
    return RequestContextAdapter()


def get_cache_service_port() -> ports.CacheServicePort:
    return cache_service


def get_rate_limiter_port() -> ports.RateLimiterPort:
    return security_rate_limiter


def get_token_service_port() -> ports.TokenServicePort:
    return JwtTokenServiceAdapter()


def get_cloud_services_port() -> ports.CloudServicesPort:
    return build_cloud_services()


def get_mail_port() -> ports.MailPort:
    return SmtpMailAdapter()


def get_payment_gateway_port() -> ports.PaymentGatewayPort:
    return SandboxPaymentGateway()


def get_migration_runner_port() -> ports.MigrationRunnerPort:
    return MigrationRunnerAdapter()


def get_outbox_queue_metrics_port() -> ports.OutboxQueueMetricsPort:
    return dynamic_outbox_queue


def get_principal_repository_port() -> ports.PrincipalRepositoryPort:
    return principal_repository.SqlAlchemyPrincipalRepository()


def get_app_settings_port() -> ports.AppSettingsPort:
    return get_settings()
