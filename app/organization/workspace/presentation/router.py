from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, File, Header, Response, UploadFile

from app.organization.workspace.presentation.schemas import WorkspaceUiUpdateRequest
from app.organization.workspace.presentation.validators import validate_workspace_layout_payload
from app.organization.workspace.wiring import build_workspace_service
from app.shared_kernel.domain.constants import Permission
from app.shared_kernel.domain.exceptions import DomainError
from app.shared_kernel.domain.ports import CloudServicesPort
from app.shared_kernel.domain.rules import MAX_LOGO_BYTES
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext
from app.shared_kernel.presentation.dependencies import (
    get_cloud_services,
    get_company_context,
    get_company_context_with_query,
    require_company_permission,
)
from app.shared_kernel.presentation.exception_handlers import raise_http_from_domain

router = APIRouter(tags=["workspace"])

_OPTIONAL_UI_FIELDS: frozenset[str] = frozenset(
    {
        "logo_url",
        "show_storefront_sidebar",
        "storefront_sidebar",
        "home_featured_limit",
        "home_blog_limit",
        "home_lookup_limit",
        "translations",
        "custom_pages",
    }
)


@router.get("/api/portal")
def public_company_portal(
    category: str | None = None,
    branch_id: str | None = None,
    lang: str | None = None,
    accept_language: str | None = Header(default=None, alias="Accept-Language"),
    ctx: CompanyContext = Depends(get_company_context),
    cloud: CloudServicesPort = Depends(get_cloud_services),
) -> dict[str, Any]:
    """Unified public company portal combining enabled modules (Commerce + Blog + Paid Lookup)."""
    try:
        return build_workspace_service().get_public_portal(
            ctx,
            cloud_provider=cloud.provider,
            category=category,
            branch_id=branch_id,
            lang=lang,
            accept_language=accept_language,
            apply_home_limits=False,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.get("/api/public/portal")
def public_homepage_portal(
    category: str | None = None,
    branch_id: str | None = None,
    lang: str | None = None,
    accept_language: str | None = Header(default=None, alias="Accept-Language"),
    ctx: CompanyContext = Depends(get_company_context),
    cloud: CloudServicesPort = Depends(get_cloud_services),
) -> dict[str, Any]:
    """Public homepage portal sliced to workspace showcase limits with bilingual resolution."""
    try:
        return build_workspace_service().get_public_portal(
            ctx,
            cloud_provider=cloud.provider,
            category=category,
            branch_id=branch_id,
            lang=lang,
            accept_language=accept_language,
            apply_home_limits=True,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.get("/api/public/pages/{slug}")
def get_public_custom_page(
    slug: str,
    lang: str | None = None,
    accept_language: str | None = Header(default=None, alias="Accept-Language"),
    ctx: CompanyContext = Depends(get_company_context),
    cloud: CloudServicesPort = Depends(get_cloud_services),
) -> dict[str, Any]:
    """Public SSR bundle for a tenant-isolated published custom storefront page."""
    try:
        return build_workspace_service().get_public_custom_page(
            ctx,
            slug,
            cloud_provider=cloud.provider,
            lang=lang,
            accept_language=accept_language,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.get("/api/public/sitemap-data")
def get_public_sitemap_data(
    ctx: CompanyContext = Depends(get_company_context),
) -> dict[str, Any]:
    try:
        return build_workspace_service().get_sitemap_data(ctx)
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.get("/api/public/workspace/logo")
def get_public_workspace_logo(
    ctx: CompanyContext = Depends(get_company_context_with_query),
    cloud: CloudServicesPort = Depends(get_cloud_services),
) -> Response:
    try:
        raw_bytes, content_type = build_workspace_service().get_logo(ctx, cloud)
        return Response(
            content=raw_bytes,
            media_type=content_type,
            headers={
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'",
                "Cache-Control": "public, max-age=300",
            },
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.get("/api/admin/layout")
@router.get("/api/admin/workspace/ui")
def get_admin_layout(
    ctx: CompanyContext = Depends(get_company_context),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.DASHBOARD_VIEW)),
) -> dict[str, Any]:
    try:
        return build_workspace_service().get_layout(ctx)
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.put("/api/admin/layout")
@router.put("/api/admin/workspace/ui")
def update_admin_layout(
    body: WorkspaceUiUpdateRequest,
    ctx: CompanyContext = Depends(get_company_context),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.LAYOUT_WRITE)),
) -> dict[str, Any]:
    role = principal.role_for_company(ctx.slug)
    raw_payload = body.model_dump()
    for field_name in _OPTIONAL_UI_FIELDS - body.model_fields_set:
        raw_payload.pop(field_name, None)
    try:
        validated = validate_workspace_layout_payload(raw_payload)
        return build_workspace_service().update_layout(
            ctx,
            validated,
            actor_email=principal.email,
            actor_role=role.value if role else "",
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.post("/api/admin/workspace/logo")
async def upload_workspace_logo(
    file: UploadFile = File(...),
    ctx: CompanyContext = Depends(get_company_context),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.LAYOUT_WRITE)),
    cloud: CloudServicesPort = Depends(get_cloud_services),
) -> dict[str, Any]:
    raw_bytes = await file.read(MAX_LOGO_BYTES + 1)
    try:
        return build_workspace_service().upload_logo(
            ctx,
            principal,
            raw_bytes,
            file.filename,
            file.content_type,
            cloud,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)
