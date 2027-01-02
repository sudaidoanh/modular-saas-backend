from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Protocol
from uuid import UUID

from app.shared_kernel.domain.ports import MailPort, TransactionHandle
from app.shared_kernel.domain.value_objects import CompanyContext


class AuditRepositoryPort(Protocol):
    def record_event(
        self,
        ctx: CompanyContext,
        actor_email: str,
        actor_role: str,
        action: str,
        resource_type: str,
        resource_id: str,
        metadata: dict[str, Any] | None = None,
        branch_id: UUID | None = None,
        request_id: str | None = None,
        conn: TransactionHandle | None = None,
    ) -> dict[str, Any]: ...

    def list_logs_paginated(
        self,
        ctx: CompanyContext,
        branch_id: str | None = None,
        q: str | None = None,
        action: str | None = None,
        request_id: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]: ...

    def list_recent_logs(
        self,
        ctx: CompanyContext,
        *,
        limit: int = 50,
        branch_id: UUID | str | None = None,
        action: str | None = None,
        action_prefixes: Sequence[str] | None = None,
        request_id: str | None = None,
        conn: TransactionHandle | None = None,
    ) -> list[dict[str, Any]]: ...

    def list_logs_by_request_id(
        self,
        ctx: CompanyContext,
        request_id: str,
        *,
        limit: int = 200,
        conn: TransactionHandle | None = None,
    ) -> list[dict[str, Any]]: ...

    def count_logs(
        self,
        ctx: CompanyContext,
        *,
        conn: TransactionHandle | None = None,
    ) -> int: ...


class OutboxRepositoryPort(Protocol):
    def enqueue_event(
        self,
        ctx: CompanyContext,
        aggregate_type: str,
        aggregate_id: str,
        event_type: str,
        payload: dict[str, Any],
        max_attempts: int = 3,
        request_id: str | None = None,
        conn: TransactionHandle | None = None,
    ) -> dict[str, Any]: ...

    def list_events_paginated(
        self,
        ctx: CompanyContext,
        status: str | None = None,
        request_id: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]: ...

    def list_recent_events(
        self,
        ctx: CompanyContext,
        *,
        limit: int = 50,
        status: str | None = None,
        aggregate_types: Sequence[str] | None = None,
        request_id: str | None = None,
        conn: TransactionHandle | None = None,
    ) -> list[dict[str, Any]]: ...

    def list_outbox_by_request_id(
        self,
        ctx: CompanyContext,
        request_id: str,
        *,
        limit: int = 200,
        conn: TransactionHandle | None = None,
    ) -> list[dict[str, Any]]: ...

    def relay_pending_events(
        self,
        ctx: CompanyContext,
        mail: MailPort,
        max_batch: int = 50,
        retry_backoff_seconds: int = 0,
        target_event_id: str | None = None,
    ) -> dict[str, int]: ...
