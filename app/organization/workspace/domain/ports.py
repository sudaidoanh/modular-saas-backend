from __future__ import annotations

from typing import Any, Protocol

from app.shared_kernel.domain.ports import TransactionHandle
from app.shared_kernel.domain.value_objects import CompanyContext


class WorkspaceRepositoryPort(Protocol):
    def get_config(
        self,
        ctx: CompanyContext,
        *,
        conn: TransactionHandle | None = None,
    ) -> dict[str, Any]: ...

    def get_ui_config(self, ctx: CompanyContext) -> dict[str, Any]: ...

    def get_sitemap_data(self, ctx: CompanyContext) -> dict[str, Any]: ...

    def update_config(
        self,
        ctx: CompanyContext,
        payload: dict[str, Any],
        actor_email: str = "system",
        actor_role: str = "",
    ) -> dict[str, Any]: ...

    def update_logo_url(
        self,
        ctx: CompanyContext,
        logo_url: str,
        *,
        actor_email: str,
        actor_role: str = "",
    ) -> int: ...

    def ensure_default_workspace_config(
        self,
        ctx: CompanyContext,
        *,
        brand_name: str,
        tagline: str = "",
        conn: TransactionHandle | None = None,
    ) -> dict[str, Any]: ...
