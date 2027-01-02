from __future__ import annotations

from app.organization.customer_portal.domain.ports import CustomerPortalRepositoryPort
from app.shared_kernel.domain.ports import TransactionHandle
from app.shared_kernel.domain.value_objects import CompanyContext


def _customer_portal_repo() -> CustomerPortalRepositoryPort:
    from app.organization.customer_portal.wiring import get_customer_portal_repository_port

    return get_customer_portal_repository_port()


def count_active_otp_challenges(
    ctx: CompanyContext,
    *,
    conn: TransactionHandle | None = None,
) -> int:
    return _customer_portal_repo().count_active_otp_challenges(ctx, conn=conn)
