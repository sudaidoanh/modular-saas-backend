from __future__ import annotations

from app.platform.application.service import PlatformApplicationService
from app.shared_kernel import wiring as sk
from app.shared_kernel.domain import ports

__all__ = [
    "build_platform_service",
]


def build_platform_service(
    *,
    settings: ports.AppSettingsPort | None = None,
    migrations: ports.MigrationRunnerPort | None = None,
    outbox_queue: ports.OutboxQueueMetricsPort | None = None,
    notification_hub: ports.NotificationHubPort | None = None,
    token_service: ports.TokenServicePort | None = None,
    principals: ports.PrincipalRepositoryPort | None = None,
    payment_gateway: ports.PaymentGatewayPort | None = None,
    mail: ports.MailPort | None = None,
) -> PlatformApplicationService:
    return PlatformApplicationService(
        settings=settings if settings is not None else sk.get_app_settings_port(),
        migrations=migrations if migrations is not None else sk.get_migration_runner_port(),
        outbox_queue=(
            outbox_queue if outbox_queue is not None else sk.get_outbox_queue_metrics_port()
        ),
        notification_hub=(
            notification_hub if notification_hub is not None else sk.get_notification_hub_port()
        ),
        token_service=(token_service if token_service is not None else sk.get_token_service_port()),
        principals=(principals if principals is not None else sk.get_principal_repository_port()),
        payment_gateway=(
            payment_gateway if payment_gateway is not None else sk.get_payment_gateway_port()
        ),
        mail=mail if mail is not None else sk.get_mail_port(),
    )
