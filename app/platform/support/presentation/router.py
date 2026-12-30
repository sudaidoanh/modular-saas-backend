from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response

from app.platform.support.application.service import PlatformSupportApplicationService
from app.platform.support.presentation.schemas import (
    PlatformMessageCreateRequest,
    PlatformSupportTicketMessageCreateRequest,
    PlatformSupportTicketUpdateRequest,
)
from app.platform.support.presentation.validators import (
    resolve_platform_read_room_key,
    resolve_platform_write_room_and_recipient,
    validate_platform_message_body,
    validate_platform_ticket_filters,
    validate_platform_ticket_update,
)
from app.shared_kernel.domain.constants import MAX_PAGE, MAX_PAGE_SIZE
from app.shared_kernel.domain.exceptions import DomainError
from app.shared_kernel.domain.value_objects import AuthPrincipal
from app.shared_kernel.presentation.dependencies import require_platform_admin
from app.shared_kernel.presentation.exception_handlers import raise_http_from_domain

router = APIRouter(prefix="/api/platform", tags=["platform-support"])


@router.get("/messages/contacts")
def list_platform_message_contacts(
    principal: AuthPrincipal = Depends(require_platform_admin),
) -> list[dict[str, Any]]:
    try:
        return PlatformSupportApplicationService().list_contacts(principal)
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.get("/messages")
def list_platform_messages(
    response: Response,
    peer_user_id: UUID | None = None,
    room_key: str | None = None,
    page: int = Query(default=1, ge=1, le=MAX_PAGE),
    page_size: int = Query(default=50, ge=1, le=MAX_PAGE_SIZE),
    principal: AuthPrincipal = Depends(require_platform_admin),
) -> list[dict[str, Any]]:
    try:
        effective_room = resolve_platform_read_room_key(
            principal.user_id,
            peer_user_id=peer_user_id,
            room_key=room_key,
        )
        items, total = PlatformSupportApplicationService().list_messages(
            room_key=effective_room,
            page=page,
            page_size=page_size,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)
    response.headers["X-Total-Count"] = str(total)
    return items


@router.post("/messages", status_code=201)
def create_platform_message(
    body: PlatformMessageCreateRequest,
    principal: AuthPrincipal = Depends(require_platform_admin),
) -> dict[str, Any]:
    try:
        clean_body = validate_platform_message_body(body.body)
        effective_room, effective_recipient = resolve_platform_write_room_and_recipient(
            principal.user_id,
            recipient_user_id=body.recipient_user_id,
            room_key=body.room_key,
        )
        return PlatformSupportApplicationService().send_message(
            principal,
            room_key=effective_room,
            recipient_user_id=effective_recipient,
            body=clean_body,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.get("/support/tickets")
def list_platform_support_tickets(
    response: Response,
    status: str | None = None,
    priority: str | None = None,
    company_slug: str | None = None,
    q: str | None = None,
    page: int = Query(default=1, ge=1, le=MAX_PAGE),
    page_size: int = Query(default=100, ge=1, le=MAX_PAGE_SIZE),
    _principal: AuthPrincipal = Depends(require_platform_admin),
) -> list[dict[str, Any]]:
    try:
        norm_status, norm_priority = validate_platform_ticket_filters(status, priority)
        items, total = PlatformSupportApplicationService().list_tickets(
            status=norm_status,
            priority=norm_priority,
            company_slug=company_slug,
            q=q,
            page=page,
            page_size=page_size,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)
    response.headers["X-Total-Count"] = str(total)
    return items


@router.get("/support/kanban")
def get_platform_support_kanban(
    priority: str | None = None,
    company_slug: str | None = None,
    assignee_user_id: UUID | None = None,
    q: str | None = None,
    principal: AuthPrincipal = Depends(require_platform_admin),
) -> dict[str, Any]:
    try:
        _, norm_priority = validate_platform_ticket_filters(None, priority)
        return PlatformSupportApplicationService().get_kanban_board(
            principal,
            priority=norm_priority,
            company_slug=company_slug,
            assignee_user_id=assignee_user_id,
            q=q,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.get("/support/tickets/{ticket_id}")
def get_platform_support_ticket(
    ticket_id: UUID,
    _principal: AuthPrincipal = Depends(require_platform_admin),
) -> dict[str, Any]:
    try:
        return PlatformSupportApplicationService().get_ticket_detail(ticket_id)
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.patch("/support/tickets/{ticket_id}")
def update_platform_support_ticket(
    ticket_id: UUID,
    body: PlatformSupportTicketUpdateRequest,
    principal: AuthPrincipal = Depends(require_platform_admin),
) -> dict[str, Any]:
    try:
        norm_status, norm_priority, norm_summary = validate_platform_ticket_update(
            body.status,
            body.priority,
            body.resolution_summary,
        )
        assignee_provided = "assignee_user_id" in body.model_fields_set
        return PlatformSupportApplicationService().update_ticket(
            principal,
            ticket_id,
            status=norm_status,
            priority=norm_priority,
            assignee_provided=assignee_provided,
            assignee_user_id=body.assignee_user_id,
            resolution_summary=norm_summary,
            version_lock=body.version_lock,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.post("/support/tickets/{ticket_id}/messages", status_code=201)
def reply_platform_support_ticket(
    ticket_id: UUID,
    body: PlatformSupportTicketMessageCreateRequest,
    principal: AuthPrincipal = Depends(require_platform_admin),
) -> dict[str, Any]:
    try:
        clean_body = validate_platform_message_body(body.body)
        return PlatformSupportApplicationService().reply_to_ticket(
            principal,
            ticket_id,
            body=clean_body,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)
