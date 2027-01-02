from __future__ import annotations

from app.organization.messaging.domain.ports import MessagingRepositoryPort
from app.shared_kernel.domain.ports import TransactionHandle
from app.shared_kernel.domain.value_objects import CompanyContext


def _messaging_repo() -> MessagingRepositoryPort:
    from app.organization.messaging.wiring import get_messaging_repository_port

    return get_messaging_repository_port()


def count_tenant_messages(
    ctx: CompanyContext,
    *,
    conn: TransactionHandle | None = None,
) -> int:
    return _messaging_repo().count_messages(ctx, conn=conn)
