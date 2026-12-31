from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import Connection

from app.organization.workspace.infrastructure.repository import SqlAlchemyWorkspaceRepository
from app.shared_kernel.domain.value_objects import CompanyContext
from app.shared_kernel.infrastructure.cache.cache_service import cache_service


def ensure_default_workspace_config(
    ctx: CompanyContext,
    *,
    brand_name: str,
    tagline: str = "",
    conn: Connection | None = None,
) -> dict[str, Any]:
    return SqlAlchemyWorkspaceRepository().ensure_default_workspace_config(
        ctx,
        brand_name=brand_name,
        tagline=tagline,
        conn=conn,
    )


def get_workspace_config(
    ctx: CompanyContext,
    *,
    conn: Connection | None = None,
) -> dict[str, Any]:
    return SqlAlchemyWorkspaceRepository().get_config(ctx, conn=conn)


def invalidate_public_portal_cache(company_id: UUID) -> int:
    return cache_service.delete_pattern("public_portal", f"{company_id}:*")
