from __future__ import annotations

from typing import Any
from uuid import UUID

from app.organization.audit.infrastructure.repository import SqlAlchemyAuditRepository
from app.organization.messaging.infrastructure.repository import (
    SqlAlchemyTenantMessagingRepository,
)
from app.shared_kernel.domain.exceptions import NotFoundError
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext
from app.shared_kernel.infrastructure.realtime.ws_hub import notification_hub


class TenantMessagingApplicationService:
    def __init__(
        self,
        repo: SqlAlchemyTenantMessagingRepository | None = None,
        audit: SqlAlchemyAuditRepository | None = None,
    ) -> None:
        self._repo = repo or SqlAlchemyTenantMessagingRepository()
        self._audit = audit or SqlAlchemyAuditRepository()

    @staticmethod
    def _actor_role_str(principal: AuthPrincipal, ctx: CompanyContext) -> str:
        role = principal.role_for_company(ctx.slug)
        return role.value if role else ""

    def list_contacts(self, ctx: CompanyContext, principal: AuthPrincipal) -> list[dict[str, Any]]:
        return self._repo.list_contacts(ctx, current_user_id=principal.user_id)

    def list_messages(
        self,
        ctx: CompanyContext,
        *,
        room_key: str,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        return self._repo.list_messages(ctx, room_key=room_key, page=page, page_size=page_size)

    def send_message(
        self,
        ctx: CompanyContext,
        principal: AuthPrincipal,
        *,
        room_key: str,
        recipient_user_id: UUID | None,
        body: str,
    ) -> dict[str, Any]:
        recipient_email: str | None = None
        if recipient_user_id is not None:
            member = self._repo.get_active_member(ctx, recipient_user_id)
            if member is None:
                raise NotFoundError(
                    f"Recipient '{recipient_user_id}' is not an active member of '{ctx.slug}'"
                )
            recipient_email = str(member["email"])

        msg = self._repo.create_message(
            ctx,
            principal=principal,
            room_key=room_key,
            recipient_user_id=recipient_user_id,
            body=body,
        )
        is_dm = recipient_user_id is not None
        if is_dm:
            notif_title = f"Direct Message from {principal.full_name}"
            notif_message = f"New direct message from {principal.full_name}"
            target_user_ids: set[str] | None = {
                str(principal.user_id),
                str(recipient_user_id),
            }
        else:
            notif_title = f"New Message from {principal.full_name}"
            notif_message = body if len(body) <= 120 else f"{body[:117]}..."
            target_user_ids = None

        notification_hub.publish_tenant(
            ctx.slug,
            "message.tenant_received",
            notif_title,
            notif_message,
            severity="info",
            metadata={
                "message_id": msg["id"],
                "room_key": msg["room_key"],
                "sender_user_id": msg["sender_user_id"],
                "sender_email": msg["sender_email"],
                "recipient_user_id": msg["recipient_user_id"],
                "recipient_email": recipient_email,
            },
            target_user_ids=target_user_ids,
        )
        return msg

    def list_support_tickets(
        self,
        ctx: CompanyContext,
        *,
        status: str | None = None,
        priority: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        return self._repo.list_support_tickets(
            ctx,
            status=status,
            priority=priority,
            page=page,
            page_size=page_size,
        )

    def create_support_ticket(
        self,
        ctx: CompanyContext,
        principal: AuthPrincipal,
        *,
        subject: str,
        description: str,
        category: str,
        priority: str,
        module_code: str,
    ) -> dict[str, Any]:
        ticket = self._repo.create_support_ticket(
            ctx,
            principal=principal,
            subject=subject,
            description=description,
            category=category,
            priority=priority,
            module_code=module_code,
        )
        self._audit.record_event(
            ctx=ctx,
            actor_email=principal.email,
            actor_role=self._actor_role_str(principal, ctx),
            action="support.ticket_created",
            resource_type="support_ticket",
            resource_id=ticket["id"],
            metadata={
                "ticket_number": ticket["ticket_number"],
                "category": ticket["category"],
                "priority": ticket["priority"],
                "module_code": ticket["module_code"],
            },
        )
        notification_hub.publish_platform(
            "support.ticket_created",
            f"New Support Ticket {ticket['ticket_number']}",
            f"[{ctx.name}] {ticket['subject']} ({ticket['priority'].upper()})",
            severity="warning",
            metadata={
                "ticket_id": ticket["id"],
                "ticket_number": ticket["ticket_number"],
                "company_id": str(ctx.company_id),
                "company_slug": ctx.slug,
                "priority": ticket["priority"],
                "category": ticket["category"],
                "status": ticket["status"],
            },
        )
        return ticket

    def get_support_ticket_detail(self, ctx: CompanyContext, ticket_id: UUID) -> dict[str, Any]:
        return self._repo.get_support_ticket_detail(ctx, ticket_id)

    def reply_to_support_ticket(
        self,
        ctx: CompanyContext,
        principal: AuthPrincipal,
        ticket_id: UUID,
        *,
        body: str,
    ) -> dict[str, Any]:
        ticket, msg = self._repo.append_tenant_ticket_message(
            ctx,
            ticket_id,
            principal=principal,
            body=body,
        )
        preview = body if len(body) <= 120 else f"{body[:117]}..."
        notification_hub.publish_platform(
            "support.ticket_message",
            f"Tenant Reply on {ticket['ticket_number']}",
            f"[{ctx.name}] {principal.email}: {preview}",
            severity="info",
            metadata={
                "ticket_id": ticket["id"],
                "ticket_number": ticket["ticket_number"],
                "message_id": msg["id"],
                "company_slug": ctx.slug,
                "sender_email": principal.email,
            },
        )
        return msg
