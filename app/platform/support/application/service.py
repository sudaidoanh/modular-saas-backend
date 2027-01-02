from __future__ import annotations

from typing import Any
from uuid import UUID

from app.platform.support.domain.ports import PlatformSupportRepositoryPort
from app.shared_kernel.domain.constants import Role
from app.shared_kernel.domain.exceptions import NotFoundError
from app.shared_kernel.domain.ports import NotificationHubPort
from app.shared_kernel.domain.value_objects import AuthPrincipal


class PlatformSupportApplicationService:
    def __init__(
        self,
        repo: PlatformSupportRepositoryPort,
        notification_hub: NotificationHubPort,
    ) -> None:
        self._repo = repo
        self._notification_hub = notification_hub

    def list_contacts(self, principal: AuthPrincipal) -> list[dict[str, Any]]:
        return self._repo.list_platform_contacts(current_user_id=principal.user_id)

    def list_messages(
        self,
        *,
        room_key: str,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        return self._repo.list_platform_messages(
            room_key=room_key,
            page=page,
            page_size=page_size,
        )

    def send_message(
        self,
        principal: AuthPrincipal,
        *,
        room_key: str,
        recipient_user_id: UUID | None,
        body: str,
    ) -> dict[str, Any]:
        recipient_email: str | None = None
        if recipient_user_id is not None:
            admin = self._repo.get_platform_admin(recipient_user_id)
            if admin is None:
                raise NotFoundError(
                    f"Recipient '{recipient_user_id}' is not a registered platform administrator"
                )
            recipient_email = str(admin["email"])

        msg = self._repo.create_platform_message(
            principal=principal,
            room_key=room_key,
            recipient_user_id=recipient_user_id,
            body=body,
        )
        is_dm = recipient_user_id is not None
        if is_dm:
            notif_title = f"Platform Direct Message — {principal.full_name}"
            notif_message = f"New direct message from {principal.full_name}"
            target_user_ids: set[str] | None = {
                str(principal.user_id),
                str(recipient_user_id),
            }
        else:
            notif_title = f"Platform Chat — {principal.full_name}"
            notif_message = body if len(body) <= 120 else f"{body[:117]}..."
            target_user_ids = None

        self._notification_hub.publish_platform(
            "message.platform_received",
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

    def list_tickets(
        self,
        *,
        status: str | None = None,
        priority: str | None = None,
        company_slug: str | None = None,
        q: str | None = None,
        page: int = 1,
        page_size: int = 100,
    ) -> tuple[list[dict[str, Any]], int]:
        return self._repo.list_tickets(
            status=status,
            priority=priority,
            company_slug=company_slug,
            q=q,
            page=page,
            page_size=page_size,
        )

    def get_kanban_board(
        self,
        principal: AuthPrincipal,
        *,
        priority: str | None = None,
        company_slug: str | None = None,
        assignee_user_id: UUID | None = None,
        q: str | None = None,
    ) -> dict[str, Any]:
        return self._repo.get_kanban_board(
            current_user_id=principal.user_id,
            priority=priority,
            company_slug=company_slug,
            assignee_user_id=assignee_user_id,
            q=q,
        )

    def get_ticket_detail(self, ticket_id: UUID) -> dict[str, Any]:
        return self._repo.get_ticket_detail(ticket_id)

    def update_ticket(
        self,
        principal: AuthPrincipal,
        ticket_id: UUID,
        *,
        status: str | None = None,
        priority: str | None = None,
        assignee_provided: bool = False,
        assignee_user_id: UUID | None = None,
        resolution_summary: str | None = None,
        version_lock: int | None = None,
    ) -> dict[str, Any]:
        assignee_email: str | None = None
        assignee_name: str | None = None
        if assignee_provided and assignee_user_id is not None:
            admin = self._repo.get_platform_admin(assignee_user_id)
            if admin is None:
                raise NotFoundError(
                    f"Assignee '{assignee_user_id}' is not a registered platform administrator"
                )
            assignee_email = str(admin["email"])
            assignee_name = str(admin["full_name"])

        has_mutations = (
            status is not None
            or priority is not None
            or assignee_provided
            or resolution_summary is not None
        )
        ticket = self._repo.update_ticket(
            ticket_id,
            status=status,
            priority=priority,
            assignee_provided=assignee_provided,
            assignee_user_id=assignee_user_id,
            assignee_email=assignee_email,
            assignee_name=assignee_name,
            resolution_summary=resolution_summary,
            expected_version_lock=version_lock,
        )
        if not has_mutations or (
            version_lock is not None and int(ticket["version_lock"]) == int(version_lock)
        ):
            return ticket

        meta = {
            "ticket_id": ticket["id"],
            "ticket_number": ticket["ticket_number"],
            "company_slug": ticket["company_slug"],
            "status": ticket["status"],
            "priority": ticket["priority"],
            "assignee_email": ticket["assignee_email"],
            "version_lock": ticket["version_lock"],
            "updated_by": principal.email,
        }
        severity = "success" if ticket["status"] in {"resolved", "closed"} else "info"
        summary_msg = (
            f"Ticket {ticket['ticket_number']} updated to '{ticket['status']}' "
            f"(priority: {ticket['priority']})"
        )
        self._notification_hub.publish_tenant(
            ticket["company_slug"],
            "support.ticket_updated",
            f"Support Ticket {ticket['ticket_number']} Updated",
            summary_msg,
            severity=severity,
            metadata=meta,
            exclude_roles={Role.MAINTENANCE_TECH.value},
        )
        self._notification_hub.publish_platform(
            "support.ticket_updated",
            f"Kanban Ticket {ticket['ticket_number']} Updated",
            f"[{ticket['company_name']}] {summary_msg}",
            severity=severity,
            metadata=meta,
        )
        return ticket

    def reply_to_ticket(
        self,
        principal: AuthPrincipal,
        ticket_id: UUID,
        *,
        body: str,
    ) -> dict[str, Any]:
        ticket, msg = self._repo.append_platform_ticket_message(
            ticket_id,
            principal=principal,
            body=body,
        )
        preview = body if len(body) <= 120 else f"{body[:117]}..."
        self._notification_hub.publish_tenant(
            ticket["company_slug"],
            "support.ticket_reply",
            f"Platform Reply on {ticket['ticket_number']}",
            f"{principal.full_name}: {preview}",
            severity="info",
            metadata={
                "ticket_id": ticket["id"],
                "ticket_number": ticket["ticket_number"],
                "message_id": msg["id"],
                "sender_email": principal.email,
            },
            exclude_roles={Role.MAINTENANCE_TECH.value},
        )
        return msg
