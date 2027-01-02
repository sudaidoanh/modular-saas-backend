from __future__ import annotations

from typing import Any, Protocol
from uuid import UUID

from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext


class PlatformSupportRepositoryPort(Protocol):
    def list_platform_contacts(self, *, current_user_id: UUID) -> list[dict[str, Any]]: ...

    def get_platform_admin(self, target_user_id: UUID) -> dict[str, Any] | None: ...

    def list_platform_messages(
        self,
        *,
        room_key: str,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]: ...

    def create_platform_message(
        self,
        *,
        principal: AuthPrincipal,
        room_key: str,
        recipient_user_id: UUID | None,
        body: str,
    ) -> dict[str, Any]: ...

    def list_tickets(
        self,
        *,
        status: str | None = None,
        priority: str | None = None,
        company_slug: str | None = None,
        q: str | None = None,
        page: int = 1,
        page_size: int = 100,
    ) -> tuple[list[dict[str, Any]], int]: ...

    def list_company_tickets(
        self,
        company_id: UUID,
        *,
        status: str | None = None,
        priority: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]: ...

    def get_kanban_board(
        self,
        *,
        current_user_id: UUID,
        priority: str | None = None,
        company_slug: str | None = None,
        assignee_user_id: UUID | None = None,
        q: str | None = None,
    ) -> dict[str, Any]: ...

    def get_ticket_detail(
        self, ticket_id: UUID, *, company_id: UUID | None = None
    ) -> dict[str, Any]: ...

    def create_company_ticket(
        self,
        ctx: CompanyContext,
        *,
        principal: AuthPrincipal,
        subject: str,
        description: str,
        category: str,
        priority: str,
        module_code: str,
    ) -> dict[str, Any]: ...

    def update_ticket(
        self,
        ticket_id: UUID,
        *,
        status: str | None = None,
        priority: str | None = None,
        assignee_provided: bool = False,
        assignee_user_id: UUID | None = None,
        assignee_email: str | None = None,
        assignee_name: str | None = None,
        resolution_summary: str | None = None,
        expected_version_lock: int | None = None,
    ) -> dict[str, Any]: ...

    def append_ticket_message(
        self,
        ticket_id: UUID,
        *,
        principal: AuthPrincipal,
        body: str,
        sender_realm: str = "platform",
        company_id: UUID | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any]]: ...

    def append_platform_ticket_message(
        self,
        ticket_id: UUID,
        *,
        principal: AuthPrincipal,
        body: str,
    ) -> tuple[dict[str, Any], dict[str, Any]]: ...

    def count_open_tickets(self, *, company_id: UUID | None = None) -> int: ...
