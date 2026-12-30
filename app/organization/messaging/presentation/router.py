from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response

from app.organization.messaging.application.service import TenantMessagingApplicationService
from app.organization.messaging.presentation.schemas import (
    TenantMessageCreateRequest,
    TenantSupportTicketCreateRequest,
    TenantSupportTicketMessageCreateRequest,
)
from app.organization.messaging.presentation.validators import (
    require_non_maintenance_tenant_staff,
    resolve_tenant_read_room_key,
    resolve_tenant_write_room_and_recipient,
    validate_message_body,
    validate_support_ticket_create,
    validate_ticket_filters,
)
from app.shared_kernel.domain.constants import MAX_PAGE, MAX_PAGE_SIZE, Permission
from app.shared_kernel.domain.exceptions import DomainError
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext
from app.shared_kernel.presentation.dependencies import (
    get_company_context,
    require_company_permission,
)
from app.shared_kernel.presentation.exception_handlers import raise_http_from_domain

router = APIRouter(prefix="/api/admin", tags=["messaging"])


@router.get("/messages/contacts")
def list_tenant_message_contacts(
    ctx: CompanyContext = Depends(get_company_context),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.DASHBOARD_VIEW)),
) -> list[dict[str, Any]]:
    try:
        return TenantMessagingApplicationService().list_contacts(ctx, principal)
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.get("/messages")
def list_tenant_messages(
    response: Response,
    peer_user_id: UUID | None = None,
    room_key: str | None = None,
    page: int = Query(default=1, ge=1, le=MAX_PAGE),
    page_size: int = Query(default=50, ge=1, le=MAX_PAGE_SIZE),
    ctx: CompanyContext = Depends(get_company_context),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.DASHBOARD_VIEW)),
) -> list[dict[str, Any]]:
    try:
        effective_room = resolve_tenant_read_room_key(
            principal.user_id,
            peer_user_id=peer_user_id,
            room_key=room_key,
        )
        items, total = TenantMessagingApplicationService().list_messages(
            ctx,
            room_key=effective_room,
            page=page,
            page_size=page_size,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)
    response.headers["X-Total-Count"] = str(total)
    return items


@router.post("/messages", status_code=201)
def create_tenant_message(
    body: TenantMessageCreateRequest,
    ctx: CompanyContext = Depends(get_company_context),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.DASHBOARD_VIEW)),
) -> dict[str, Any]:
    try:
        clean_body = validate_message_body(body.body)
        effective_room, effective_recipient = resolve_tenant_write_room_and_recipient(
            principal.user_id,
            recipient_user_id=body.recipient_user_id,
            room_key=body.room_key,
        )
        return TenantMessagingApplicationService().send_message(
            ctx,
            principal,
            room_key=effective_room,
            recipient_user_id=effective_recipient,
            body=clean_body,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.get("/support/tickets")
def list_tenant_support_tickets(
    response: Response,
    status: str | None = None,
    priority: str | None = None,
    page: int = Query(default=1, ge=1, le=MAX_PAGE),
    page_size: int = Query(default=50, ge=1, le=MAX_PAGE_SIZE),
    ctx: CompanyContext = Depends(get_company_context),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.DASHBOARD_VIEW)),
) -> list[dict[str, Any]]:
    try:
        require_non_maintenance_tenant_staff(principal, ctx.slug)
        norm_status, norm_priority = validate_ticket_filters(status, priority)
        items, total = TenantMessagingApplicationService().list_support_tickets(
            ctx,
            status=norm_status,
            priority=norm_priority,
            page=page,
            page_size=page_size,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)
    response.headers["X-Total-Count"] = str(total)
    return items


@router.post("/support/tickets", status_code=201)
def create_tenant_support_ticket(
    body: TenantSupportTicketCreateRequest,
    ctx: CompanyContext = Depends(get_company_context),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.DASHBOARD_VIEW)),
) -> dict[str, Any]:
    try:
        require_non_maintenance_tenant_staff(principal, ctx.slug)
        subj, desc, cat, pri, mod = validate_support_ticket_create(
            body.subject,
            body.description,
            body.category,
            body.priority,
            body.module_code,
        )
        return TenantMessagingApplicationService().create_support_ticket(
            ctx,
            principal,
            subject=subj,
            description=desc,
            category=cat,
            priority=pri,
            module_code=mod,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.get("/support/tickets/{ticket_id}")
def get_tenant_support_ticket(
    ticket_id: UUID,
    ctx: CompanyContext = Depends(get_company_context),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.DASHBOARD_VIEW)),
) -> dict[str, Any]:
    try:
        require_non_maintenance_tenant_staff(principal, ctx.slug)
        return TenantMessagingApplicationService().get_support_ticket_detail(ctx, ticket_id)
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.post("/support/tickets/{ticket_id}/messages", status_code=201)
def reply_tenant_support_ticket(
    ticket_id: UUID,
    body: TenantSupportTicketMessageCreateRequest,
    ctx: CompanyContext = Depends(get_company_context),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.DASHBOARD_VIEW)),
) -> dict[str, Any]:
    try:
        require_non_maintenance_tenant_staff(principal, ctx.slug)
        clean_body = validate_message_body(body.body)
        return TenantMessagingApplicationService().reply_to_support_ticket(
            ctx,
            principal,
            ticket_id,
            body=clean_body,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)
