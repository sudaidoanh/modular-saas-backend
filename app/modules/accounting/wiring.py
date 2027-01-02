from __future__ import annotations

from app.modules.accounting.application.service import AccountingApplicationService
from app.modules.accounting.domain.ports import AccountingRepositoryPort
from app.modules.accounting.infrastructure.repository import SqlAlchemyAccountingRepository

__all__ = [
    "build_accounting_service",
    "get_accounting_repository_port",
]


def get_accounting_repository_port() -> AccountingRepositoryPort:
    return SqlAlchemyAccountingRepository()


def build_accounting_service(
    accounting: AccountingRepositoryPort | None = None,
) -> AccountingApplicationService:
    return AccountingApplicationService(
        accounting=accounting if accounting is not None else get_accounting_repository_port()
    )
