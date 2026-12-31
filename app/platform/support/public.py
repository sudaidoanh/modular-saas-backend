from __future__ import annotations

from typing import Any
from uuid import UUID

from app.platform.support.infrastructure.repository import SqlAlchemyPlatformSupportRepository
from app.shared_kernel.domain.exceptions import ValidationError
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext


def list_company_tickets(
    company_id: UUID,
    *,
    status: str | None = None,
    priority: str | None = None,
    page: int = 1,
    page_size: int = 50,
) -> tuple[list[dict[str, Any]], int]:
    return SqlAlchemyPlatformSupportRepository().list_company_tickets(
        company_id,
        status=status,
        priority=priority,
        page=page,
        page_size=page_size,
    )


def get_company_ticket_detail(company_id: UUID, ticket_id: UUID) -> dict[str, Any]:
    return SqlAlchemyPlatformSupportRepository().get_ticket_detail(
        ticket_id,
        company_id=company_id,
    )


def create_company_ticket(
    ctx: CompanyContext,
    *,
    principal: AuthPrincipal,
    subject: str,
    description: str,
    category: str,
    priority: str,
    module_code: str,
) -> dict[str, Any]:
    return SqlAlchemyPlatformSupportRepository().create_company_ticket(
        ctx,
        principal=principal,
        subject=subject,
        description=description,
        category=category,
        priority=priority,
        module_code=module_code,
    )


def append_ticket_message(
    ticket_id: UUID,
    *,
    principal: AuthPrincipal,
    body: str,
    sender_realm: str = "tenant",
    company_id: UUID | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    if sender_realm != "platform" and company_id is None:
        raise ValidationError("company_id is required for non-platform ticket messages")
    return SqlAlchemyPlatformSupportRepository().append_ticket_message(
        ticket_id,
        principal=principal,
        body=body,
        sender_realm=sender_realm,
        company_id=company_id,
    )


def count_open_tickets(*, company_id: UUID | None = None) -> int:
    return SqlAlchemyPlatformSupportRepository().count_open_tickets(company_id=company_id)
