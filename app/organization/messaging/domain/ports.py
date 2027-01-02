from __future__ import annotations

from typing import Any, Protocol
from uuid import UUID

from app.shared_kernel.domain.ports import TransactionHandle
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext


class MessagingRepositoryPort(Protocol):
    def count_messages(
        self,
        ctx: CompanyContext,
        *,
        conn: TransactionHandle | None = None,
    ) -> int: ...

    def list_contacts(
        self, ctx: CompanyContext, *, current_user_id: UUID
    ) -> list[dict[str, Any]]: ...

    def get_active_member(
        self, ctx: CompanyContext, target_user_id: UUID
    ) -> dict[str, Any] | None: ...

    def list_messages(
        self,
        ctx: CompanyContext,
        *,
        room_key: str,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]: ...

    def create_message(
        self,
        ctx: CompanyContext,
        *,
        principal: AuthPrincipal,
        room_key: str,
        recipient_user_id: UUID | None,
        body: str,
    ) -> dict[str, Any]: ...

    def list_support_tickets(
        self,
        ctx: CompanyContext,
        *,
        status: str | None = None,
        priority: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]: ...

    def create_support_ticket(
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

    def get_support_ticket_detail(self, ctx: CompanyContext, ticket_id: UUID) -> dict[str, Any]: ...

    def append_tenant_ticket_message(
        self,
        ctx: CompanyContext,
        ticket_id: UUID,
        *,
        principal: AuthPrincipal,
        body: str,
    ) -> tuple[dict[str, Any], dict[str, Any]]: ...
