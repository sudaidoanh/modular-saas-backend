from __future__ import annotations

from typing import Any
from uuid import UUID

from app.organization.workspace.domain.ports import WorkspaceRepositoryPort
from app.shared_kernel.domain.ports import CacheServicePort, TransactionHandle
from app.shared_kernel.domain.value_objects import CompanyContext


def _workspace_repo() -> WorkspaceRepositoryPort:
    from app.organization.workspace.wiring import get_workspace_repository_port

    return get_workspace_repository_port()


def _workspace_cache() -> CacheServicePort:
    from app.organization.workspace.wiring import get_workspace_cache_port

    return get_workspace_cache_port()


def ensure_default_workspace_config(
    ctx: CompanyContext,
    *,
    brand_name: str,
    tagline: str = "",
    conn: TransactionHandle | None = None,
) -> dict[str, Any]:
    return _workspace_repo().ensure_default_workspace_config(
        ctx,
        brand_name=brand_name,
        tagline=tagline,
        conn=conn,
    )


def get_workspace_config(
    ctx: CompanyContext,
    *,
    conn: TransactionHandle | None = None,
) -> dict[str, Any]:
    return _workspace_repo().get_config(ctx, conn=conn)


def invalidate_public_portal_cache(company_id: UUID) -> int:
    return _workspace_cache().delete_pattern("public_portal", f"{company_id}:*")
