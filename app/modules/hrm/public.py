from __future__ import annotations

from app.modules.hrm.domain.ports import HrmRepositoryPort
from app.shared_kernel.domain.ports import TransactionHandle
from app.shared_kernel.domain.value_objects import CompanyContext


def _hrm_repo() -> HrmRepositoryPort:
    from app.modules.hrm.wiring import get_hrm_repository_port

    return get_hrm_repository_port()


def count_employees(
    ctx: CompanyContext,
    *,
    conn: TransactionHandle | None = None,
) -> int:
    return _hrm_repo().count_employees(ctx, conn=conn)
