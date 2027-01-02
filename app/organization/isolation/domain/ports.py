from __future__ import annotations

from typing import Any, Protocol

from app.shared_kernel.domain.value_objects import CompanyContext


class IsolationRepositoryPort(Protocol):
    def check_db_ready(self) -> bool: ...

    def get_db_pool_metrics(self) -> dict[str, Any]: ...

    def get_redis_status(self) -> dict[str, Any]: ...

    def get_dashboard_stats(self, ctx: CompanyContext) -> dict[str, Any]: ...

    def run_isolation_proof(self, ctx: CompanyContext) -> dict[str, Any]: ...
