from __future__ import annotations

from app.organization.audit.application.service import (
    AuditApplicationService,
    OutboxRelayApplicationService,
)
from app.organization.audit.domain.ports import AuditRepositoryPort, OutboxRepositoryPort
from app.organization.audit.infrastructure.repository import (
    SqlAlchemyAuditRepository,
    SqlAlchemyOutboxRepository,
)
from app.shared_kernel import wiring as sk
from app.shared_kernel.domain import ports

__all__ = [
    "build_audit_service",
    "build_outbox_relay_service",
    "get_audit_repository_port",
    "get_outbox_mail_port",
    "get_outbox_repository_port",
]


def get_audit_repository_port() -> AuditRepositoryPort:
    return SqlAlchemyAuditRepository()


def get_outbox_repository_port() -> OutboxRepositoryPort:
    return SqlAlchemyOutboxRepository()


def get_outbox_mail_port() -> ports.MailPort:
    return sk.get_mail_port()


def build_audit_service(
    audit_repo: AuditRepositoryPort | None = None,
    outbox_repo: OutboxRepositoryPort | None = None,
    *,
    tokens: ports.TokenServicePort | None = None,
    principals: ports.PrincipalRepositoryPort | None = None,
    outbox_queue: ports.OutboxQueueMetricsPort | None = None,
    notifications: ports.NotificationHubPort | None = None,
) -> AuditApplicationService:
    return AuditApplicationService(
        audit_repo=audit_repo if audit_repo is not None else get_audit_repository_port(),
        outbox_repo=outbox_repo if outbox_repo is not None else get_outbox_repository_port(),
        tokens=tokens if tokens is not None else sk.get_token_service_port(),
        principals=principals if principals is not None else sk.get_principal_repository_port(),
        outbox_queue=(
            outbox_queue if outbox_queue is not None else sk.get_outbox_queue_metrics_port()
        ),
        notifications=(
            notifications if notifications is not None else sk.get_notification_hub_port()
        ),
    )


def build_outbox_relay_service(
    outbox_repo: OutboxRepositoryPort | None = None,
    *,
    mail: ports.MailPort | None = None,
    request_ctx: ports.RequestContextPort | None = None,
) -> OutboxRelayApplicationService:
    return OutboxRelayApplicationService(
        outbox_repo=outbox_repo if outbox_repo is not None else get_outbox_repository_port(),
        mail=mail if mail is not None else sk.get_mail_port(),
        request_ctx=request_ctx if request_ctx is not None else sk.get_request_context_port(),
    )
