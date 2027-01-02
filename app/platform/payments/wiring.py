from __future__ import annotations

from app.platform.payments.application.use_cases import UnifiedPaymentWebhookUseCase
from app.platform.payments.domain.ports import PaymentWebhookRepositoryPort
from app.platform.payments.infrastructure.repository import SqlAlchemyPaymentWebhookRepository
from app.shared_kernel import wiring as sk
from app.shared_kernel.domain import ports

__all__ = [
    "build_payment_webhook_use_case",
    "get_payment_webhook_repository_port",
]


def get_payment_webhook_repository_port() -> PaymentWebhookRepositoryPort:
    return SqlAlchemyPaymentWebhookRepository()


def build_payment_webhook_use_case(
    gateway: ports.PaymentGatewayPort | None = None,
    mail: ports.MailPort | None = None,
    repo: PaymentWebhookRepositoryPort | None = None,
    *,
    request_ctx: ports.RequestContextPort | None = None,
    notification_hub: ports.NotificationHubPort | None = None,
) -> UnifiedPaymentWebhookUseCase:
    return UnifiedPaymentWebhookUseCase(
        gateway=gateway if gateway is not None else sk.get_payment_gateway_port(),
        mail=mail if mail is not None else sk.get_mail_port(),
        repo=repo if repo is not None else get_payment_webhook_repository_port(),
        request_ctx=request_ctx if request_ctx is not None else sk.get_request_context_port(),
        notification_hub=(
            notification_hub if notification_hub is not None else sk.get_notification_hub_port()
        ),
    )
