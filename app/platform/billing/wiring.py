from __future__ import annotations

from app.platform.billing.application.service import (
    AnniversaryBillingApplicationService,
    MonthlyCloseApplicationService,
    RetentionWorkerApplicationService,
)
from app.platform.billing.domain.ports import (
    BillingRepositoryPort,
    OwnerBillingRepositoryPort,
    OwnerRetentionRepositoryPort,
)
from app.platform.billing.infrastructure.owner_billing_repository import (
    SqlAlchemyOwnerBillingRepository,
)
from app.platform.billing.infrastructure.owner_retention_repository import (
    SqlAlchemyOwnerRetentionRepository,
)
from app.platform.billing.infrastructure.repository import SqlAlchemyBillingRepository
from app.shared_kernel import wiring as sk
from app.shared_kernel.domain import ports

__all__ = [
    "build_anniversary_billing_service",
    "build_monthly_close_service",
    "build_retention_worker_service",
    "get_billing_repository_port",
    "get_owner_billing_repository_port",
    "get_owner_retention_repository_port",
]


def get_billing_repository_port() -> BillingRepositoryPort:
    return SqlAlchemyBillingRepository()


def get_owner_billing_repository_port() -> OwnerBillingRepositoryPort:
    return SqlAlchemyOwnerBillingRepository()


def get_owner_retention_repository_port() -> OwnerRetentionRepositoryPort:
    return SqlAlchemyOwnerRetentionRepository()


def build_monthly_close_service(
    billing_repo: BillingRepositoryPort | None = None,
) -> MonthlyCloseApplicationService:
    return MonthlyCloseApplicationService(
        billing_repo=billing_repo if billing_repo is not None else get_billing_repository_port(),
    )


def build_anniversary_billing_service(
    owner_billing_repo: OwnerBillingRepositoryPort | None = None,
    *,
    default_mail: ports.MailPort | None = None,
) -> AnniversaryBillingApplicationService:
    return AnniversaryBillingApplicationService(
        owner_billing_repo=(
            owner_billing_repo
            if owner_billing_repo is not None
            else get_owner_billing_repository_port()
        ),
        default_mail=default_mail if default_mail is not None else sk.get_mail_port(),
    )


def build_retention_worker_service(
    owner_retention_repo: OwnerRetentionRepositoryPort | None = None,
    *,
    default_mail: ports.MailPort | None = None,
) -> RetentionWorkerApplicationService:
    return RetentionWorkerApplicationService(
        owner_retention_repo=(
            owner_retention_repo
            if owner_retention_repo is not None
            else get_owner_retention_repository_port()
        ),
        default_mail=default_mail if default_mail is not None else sk.get_mail_port(),
    )
