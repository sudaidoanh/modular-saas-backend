from __future__ import annotations

from typing import Any

from app.organization.isolation.infrastructure.repository import SqlAlchemyIsolationRepository
from app.shared_kernel.domain.value_objects import CompanyContext


def run_isolation_proof(ctx: CompanyContext) -> dict[str, Any]:
    return SqlAlchemyIsolationRepository().run_isolation_proof(ctx)
