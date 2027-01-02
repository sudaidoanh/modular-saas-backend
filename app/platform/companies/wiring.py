from __future__ import annotations

from app.platform.companies.domain.ports import CompanyRepositoryPort
from app.platform.companies.infrastructure.repository import SqlAlchemyCompanyRepository

__all__ = [
    "get_company_repository_port",
]


def get_company_repository_port() -> CompanyRepositoryPort:
    return SqlAlchemyCompanyRepository()
