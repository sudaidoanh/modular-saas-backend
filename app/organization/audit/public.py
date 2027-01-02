from __future__ import annotations

from collections.abc import Sequence
from typing import Any
from uuid import UUID

from app.organization.audit.domain.ports import AuditRepositoryPort, OutboxRepositoryPort
from app.shared_kernel.domain.ports import MailPort, TransactionHandle
from app.shared_kernel.domain.value_objects import CompanyContext


def _audit_repo() -> AuditRepositoryPort:
    from app.organization.audit.wiring import get_audit_repository_port

    return get_audit_repository_port()


def _outbox_repo() -> OutboxRepositoryPort:
    from app.organization.audit.wiring import get_outbox_repository_port

    return get_outbox_repository_port()


def _default_mail() -> MailPort:
    from app.organization.audit.wiring import get_outbox_mail_port

    return get_outbox_mail_port()


def record_audit_event(
    ctx: CompanyContext,
    *,
    actor_email: str,
    actor_role: str,
    action: str,
    resource_type: str,
    resource_id: str = "",
    branch_id: UUID | None = None,
    metadata: dict[str, Any] | None = None,
    conn: TransactionHandle | None = None,
) -> dict[str, Any]:
    return _audit_repo().record_event(
        ctx=ctx,
        actor_email=actor_email,
        actor_role=actor_role,
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        metadata=metadata,
        branch_id=branch_id,
        conn=conn,
    )


def enqueue_outbox_event(
    ctx: CompanyContext,
    *,
    aggregate_type: str,
    aggregate_id: str,
    event_type: str,
    payload: dict[str, Any],
    max_attempts: int = 3,
    conn: TransactionHandle | None = None,
) -> dict[str, Any]:
    return _outbox_repo().enqueue_event(
        ctx=ctx,
        aggregate_type=aggregate_type,
        aggregate_id=aggregate_id,
        event_type=event_type,
        payload=payload,
        max_attempts=max_attempts,
        conn=conn,
    )


def list_recent_audit_logs(
    ctx: CompanyContext,
    *,
    limit: int = 50,
    branch_id: UUID | str | None = None,
    action: str | None = None,
    action_prefixes: Sequence[str] | None = None,
    request_id: str | None = None,
    conn: TransactionHandle | None = None,
) -> list[dict[str, Any]]:
    return _audit_repo().list_recent_logs(
        ctx,
        limit=limit,
        branch_id=branch_id,
        action=action,
        action_prefixes=action_prefixes,
        request_id=request_id,
        conn=conn,
    )


def list_recent_outbox_events(
    ctx: CompanyContext,
    *,
    limit: int = 50,
    status: str | None = None,
    aggregate_types: Sequence[str] | None = None,
    request_id: str | None = None,
    conn: TransactionHandle | None = None,
) -> list[dict[str, Any]]:
    return _outbox_repo().list_recent_events(
        ctx,
        limit=limit,
        status=status,
        aggregate_types=aggregate_types,
        request_id=request_id,
        conn=conn,
    )


def relay_outbox_events(
    ctx: CompanyContext,
    *,
    max_batch: int = 10,
    retry_backoff_seconds: int = 30,
    target_event_id: str | None = None,
    mail: MailPort | None = None,
) -> dict[str, int]:
    adapter: MailPort = mail if mail is not None else _default_mail()
    return _outbox_repo().relay_pending_events(
        ctx,
        adapter,
        max_batch=max_batch,
        retry_backoff_seconds=retry_backoff_seconds,
        target_event_id=target_event_id,
    )


def process_pending_outbox(
    ctx: CompanyContext,
    *,
    limit: int = 20,
    mail: MailPort | None = None,
    retry_backoff_seconds: int = 30,
) -> int:
    result = relay_outbox_events(
        ctx,
        max_batch=limit,
        retry_backoff_seconds=retry_backoff_seconds,
        mail=mail,
    )
    return int(result.get("relayed_count", 0))


def process_single_outbox_event(
    ctx: CompanyContext,
    event_id: UUID,
    *,
    mail: MailPort | None = None,
    retry_backoff_seconds: int = 30,
) -> bool:
    result = relay_outbox_events(
        ctx,
        max_batch=1,
        retry_backoff_seconds=retry_backoff_seconds,
        target_event_id=str(event_id),
        mail=mail,
    )
    return int(result.get("relayed_count", 0)) > 0


def count_audit_logs(
    ctx: CompanyContext,
    *,
    conn: TransactionHandle | None = None,
) -> int:
    return _audit_repo().count_logs(ctx, conn=conn)
