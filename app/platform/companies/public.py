from __future__ import annotations

from collections.abc import Sequence
from typing import Any
from uuid import UUID

from sqlalchemy import Connection

from app.platform.companies.infrastructure.repository import SqlAlchemyCompanyRepository
from app.shared_kernel.domain.exceptions import NotFoundError
from app.shared_kernel.domain.value_objects import CompanyContext


def get_company_by_slug(slug: str) -> CompanyContext | None:
    try:
        return SqlAlchemyCompanyRepository().get_active_company_by_slug(slug)
    except NotFoundError:
        return None


def get_companies_by_ids(
    company_ids: Sequence[UUID],
    *,
    active_only: bool = False,
    conn: Connection | None = None,
) -> dict[UUID, dict[str, Any]]:
    return SqlAlchemyCompanyRepository().get_companies_by_ids(
        company_ids,
        active_only=active_only,
        conn=conn,
    )


def list_active_companies() -> list[dict[str, Any]]:
    return [
        company
        for company in SqlAlchemyCompanyRepository().list_companies()
        if str(company.get("status", "")) == "active"
    ]
