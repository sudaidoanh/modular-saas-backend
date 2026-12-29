from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import text

from app.modules.blog.presentation.router import SqlAlchemyBlogRepository
from app.modules.commerce.presentation.router import SqlAlchemyCommerceRepository
from app.modules.lookup.presentation.router import SqlAlchemyLookupRepository
from app.organization.branches.presentation.router import SqlAlchemyBranchRepository
from app.shared_kernel.domain.constants import (
    DEFAULT_ACCENT_COLOR,
    DEFAULT_SURFACE_THEME,
    ModuleKey,
    Permission,
)
from app.shared_kernel.domain.exceptions import NotFoundError
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext
from app.shared_kernel.infrastructure.cloud.factory import CloudServices
from app.shared_kernel.infrastructure.db.session import company_session
from app.shared_kernel.presentation.dependencies import (
    get_cloud_services,
    get_company_context,
    require_company_permission,
)

router = APIRouter(tags=["workspace"])


class WorkspaceLayoutUpdateRequest(BaseModel):
    brand_name: str = Field(..., min_length=2, max_length=120)
    tagline: str = ""
    accent_color: str = DEFAULT_ACCENT_COLOR
    surface_theme: str = DEFAULT_SURFACE_THEME
    seo_title: str = ""
    seo_description: str = ""
    seo_keywords: str = ""
    header_menu: list[dict[str, Any]] = Field(default_factory=list)
    homepage_blocks: list[dict[str, Any]] = Field(default_factory=list)
    sidebar_items: list[dict[str, Any]] = Field(default_factory=list)
    dashboard_panels: list[dict[str, Any]] = Field(default_factory=list)


class SqlAlchemyWorkspaceRepository:
    def get_config(self, ctx: CompanyContext) -> dict[str, Any]:
        with company_session(ctx) as conn:
            row = (
                conn.execute(
                    text("SELECT * FROM workspace_ui_configs WHERE company_id = :cid"),
                    {"cid": ctx.company_id},
                )
                .mappings()
                .first()
            )
            if not row:
                raise NotFoundError("Workspace UI config not found")
            return {
                "company_id": str(row["company_id"]),
                "slug": ctx.slug,
                "industry": ctx.industry,
                "schema_name": ctx.schema_name,
                "brand_name": row["brand_name"],
                "tagline": row["tagline"],
                "accent_color": row["accent_color"],
                "surface_theme": row["surface_theme"],
                "seo_title": row["seo_title"] or f"{row['brand_name']} — Portal",
                "seo_description": row["seo_description"] or row["tagline"],
                "seo_keywords": row["seo_keywords"] or ctx.industry,
                "header_menu": row["header_menu_json"],
                "homepage_blocks": row["homepage_blocks_json"],
                "sidebar_items": row["sidebar_items_json"],
                "dashboard_panels": row["dashboard_panels_json"],
                "updated_at": row["updated_at"].isoformat(),
            }

    def update_config(self, ctx: CompanyContext, payload: dict[str, Any]) -> dict[str, Any]:
        with company_session(ctx) as conn:
            conn.execute(
                text(
                    "UPDATE workspace_ui_configs SET brand_name = :brand, tagline = :tag, "
                    "accent_color = :acc, surface_theme = :thm, seo_title = :st, "
                    "seo_description = :sd, seo_keywords = :sk, "
                    "header_menu_json = CAST(:menu AS jsonb), "
                    "homepage_blocks_json = CAST(:blocks AS jsonb), "
                    "sidebar_items_json = CAST(:side AS jsonb), "
                    "dashboard_panels_json = CAST(:pan AS jsonb), updated_at = NOW() "
                    "WHERE company_id = :cid"
                ),
                {
                    "cid": ctx.company_id,
                    "brand": payload["brand_name"],
                    "tag": payload.get("tagline", ""),
                    "acc": payload.get("accent_color", DEFAULT_ACCENT_COLOR),
                    "thm": payload.get("surface_theme", DEFAULT_SURFACE_THEME),
                    "st": payload.get("seo_title", ""),
                    "sd": payload.get("seo_description", ""),
                    "sk": payload.get("seo_keywords", ""),
                    "menu": json.dumps(payload.get("header_menu", [])),
                    "blocks": json.dumps(payload.get("homepage_blocks", [])),
                    "side": json.dumps(payload.get("sidebar_items", [])),
                    "pan": json.dumps(payload.get("dashboard_panels", [])),
                },
            )
        return self.get_config(ctx)


@router.get("/api/portal")
def public_company_portal(
    category: str | None = None,
    branch_id: str | None = None,
    ctx: CompanyContext = Depends(get_company_context),
    cloud: CloudServices = Depends(get_cloud_services),
) -> dict[str, Any]:
    """Unified public company portal combining enabled modules (Commerce + Blog + Paid Lookup)."""
    commerce = SqlAlchemyCommerceRepository()
    return {
        "company": {
            "id": str(ctx.company_id),
            "slug": ctx.slug,
            "name": ctx.name,
            "industry": ctx.industry,
            "schema_name": ctx.schema_name,
            "plan_code": ctx.plan_code,
            "enabled_modules": sorted(m.value for m in ctx.enabled_modules),
        },
        "cloud_provider": cloud.provider,
        "ui_config": SqlAlchemyWorkspaceRepository().get_config(ctx),
        "branches": SqlAlchemyBranchRepository().list_branches(ctx),
        "categories": commerce.list_categories(ctx) if ctx.has_module(ModuleKey.COMMERCE) else [],
        "products": (
            commerce.list_products(ctx, category_slug=category, branch_id=branch_id)
            if ctx.has_module(ModuleKey.COMMERCE)
            else []
        ),
        "blog_posts": (
            SqlAlchemyBlogRepository().list_posts(ctx, published_only=True)
            if ctx.has_module(ModuleKey.BLOG)
            else []
        ),
        "lookup_records": (
            SqlAlchemyLookupRepository().list_public_previews(ctx)
            if ctx.has_module(ModuleKey.LOOKUP)
            else []
        ),
    }


@router.get("/api/admin/layout")
def get_admin_layout(
    ctx: CompanyContext = Depends(get_company_context),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.DASHBOARD_VIEW)),
) -> dict[str, Any]:
    return SqlAlchemyWorkspaceRepository().get_config(ctx)


@router.put("/api/admin/layout")
def update_admin_layout(
    body: WorkspaceLayoutUpdateRequest,
    ctx: CompanyContext = Depends(get_company_context),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.LAYOUT_WRITE)),
) -> dict[str, Any]:
    return SqlAlchemyWorkspaceRepository().update_config(ctx, body.model_dump())
