from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from app.organization.workspace.application.service import WorkspaceApplicationService
from app.organization.workspace.presentation.schemas import WorkspaceLayoutUpdateRequest
from app.organization.workspace.presentation.validators import validate_workspace_layout_payload
from app.shared_kernel.domain.constants import Permission
from app.shared_kernel.domain.exceptions import DomainError
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext
from app.shared_kernel.infrastructure.cloud.factory import CloudServices
from app.shared_kernel.presentation.dependencies import (
    get_cloud_services,
    get_company_context,
    require_company_permission,
)
from app.shared_kernel.presentation.exception_handlers import raise_http_from_domain

router = APIRouter(tags=["workspace"])


@router.get("/api/portal")
def public_company_portal(
    category: str | None = None,
    branch_id: str | None = None,
    ctx: CompanyContext = Depends(get_company_context),
    cloud: CloudServices = Depends(get_cloud_services),
) -> dict[str, Any]:
    """Unified public company portal combining enabled modules (Commerce + Blog + Paid Lookup)."""
    try:
        return WorkspaceApplicationService().get_public_portal(
            ctx,
            cloud_provider=cloud.provider,
            category=category,
            branch_id=branch_id,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.get("/api/public/sitemap-data")
def get_public_sitemap_data(
    ctx: CompanyContext = Depends(get_company_context),
) -> dict[str, Any]:
    try:
        return WorkspaceApplicationService().get_sitemap_data(ctx)
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.get("/api/admin/layout")
def get_admin_layout(
    ctx: CompanyContext = Depends(get_company_context),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.DASHBOARD_VIEW)),
) -> dict[str, Any]:
    try:
        return WorkspaceApplicationService().get_layout(ctx)
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.put("/api/admin/layout")
def update_admin_layout(
    body: WorkspaceLayoutUpdateRequest,
    ctx: CompanyContext = Depends(get_company_context),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.LAYOUT_WRITE)),
) -> dict[str, Any]:
    role = principal.role_for_company(ctx.slug)
    try:
        validated = validate_workspace_layout_payload(body.model_dump())
        return WorkspaceApplicationService().update_layout(
            ctx,
            validated,
            actor_email=principal.email,
            actor_role=role.value if role else "",
        )
    except DomainError as exc:
        raise_http_from_domain(exc)
