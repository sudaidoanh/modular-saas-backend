from __future__ import annotations

from typing import Any

from app.organization.isolation.domain.ports import IsolationRepositoryPort
from app.shared_kernel.domain.value_objects import CompanyContext


def _isolation_repo() -> IsolationRepositoryPort:
    from app.organization.isolation.wiring import get_isolation_repository_port

    return get_isolation_repository_port()


def run_isolation_proof(ctx: CompanyContext) -> dict[str, Any]:
    return _isolation_repo().run_isolation_proof(ctx)
