from __future__ import annotations

from sqlalchemy import Connection

from app.organization.customer_portal.infrastructure.repository import (
    SqlAlchemyCustomerPortalRepository,
)
from app.shared_kernel.domain.value_objects import CompanyContext


def count_active_otp_challenges(
    ctx: CompanyContext,
    *,
    conn: Connection | None = None,
) -> int:
    return SqlAlchemyCustomerPortalRepository().count_active_otp_challenges(ctx, conn=conn)
