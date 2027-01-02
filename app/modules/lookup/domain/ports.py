from __future__ import annotations

from typing import Any, Protocol
from uuid import UUID

from app.shared_kernel.domain.constants import PaymentEventType
from app.shared_kernel.domain.ports import TransactionHandle
from app.shared_kernel.domain.value_objects import CompanyContext


class LookupRepositoryPort(Protocol):
    def list_public_previews(
        self,
        ctx: CompanyContext,
        *,
        conn: TransactionHandle | None = None,
    ) -> list[dict[str, Any]]: ...

    def list_public_previews_paginated(
        self,
        ctx: CompanyContext,
        *,
        q: str | None = None,
        category: str | None = None,
        page: int = 1,
        page_size: int = 20,
        conn: TransactionHandle | None = None,
    ) -> tuple[list[dict[str, Any]], int]: ...

    def get_admin_record(self, ctx: CompanyContext, record_id: UUID) -> dict[str, Any]: ...

    def list_admin_records(self, ctx: CompanyContext) -> list[dict[str, Any]]: ...

    def list_admin_records_paginated(
        self,
        ctx: CompanyContext,
        *,
        q: str | None = None,
        category: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]: ...

    def create_record(self, ctx: CompanyContext, data: dict[str, Any]) -> dict[str, Any]: ...

    def update_record(
        self, ctx: CompanyContext, record_id: UUID, data: dict[str, Any]
    ) -> dict[str, Any]: ...

    def delete_record(self, ctx: CompanyContext, record_id: UUID) -> None: ...

    def create_paid_lookup_order(
        self, ctx: CompanyContext, record_code: str, requester_email: str
    ) -> dict[str, Any]: ...

    def unlock_lookup_order_from_webhook(
        self,
        ctx: CompanyContext,
        lookup_order_id: UUID,
        *,
        event_type: str = PaymentEventType.SUCCEEDED.value,
        conn: TransactionHandle | None = None,
    ) -> dict[str, Any]: ...

    def list_customer_lookup_orders_paginated(
        self,
        ctx: CompanyContext,
        *,
        requester_email: str,
        page: int = 1,
        page_size: int = 50,
        conn: TransactionHandle | None = None,
    ) -> tuple[list[dict[str, Any]], int]: ...

    def count_records(
        self,
        ctx: CompanyContext,
        *,
        conn: TransactionHandle | None = None,
    ) -> int: ...
