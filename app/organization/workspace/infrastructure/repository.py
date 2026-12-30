from __future__ import annotations

import json
from typing import Any

from sqlalchemy import text

from app.organization.audit.infrastructure.repository import SqlAlchemyAuditRepository
from app.shared_kernel.domain.constants import (
    DEFAULT_ACCENT_COLOR,
    DEFAULT_SURFACE_THEME,
    ModuleKey,
)
from app.shared_kernel.domain.exceptions import ConflictError, NotFoundError
from app.shared_kernel.domain.value_objects import CompanyContext
from app.shared_kernel.infrastructure.db.session import company_session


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
                "version_lock": int(row["version_lock"]),
                "updated_at": row["updated_at"].isoformat(),
            }

    def get_ui_config(self, ctx: CompanyContext) -> dict[str, Any]:
        return self.get_config(ctx)

    def get_sitemap_data(self, ctx: CompanyContext) -> dict[str, Any]:
        ui = self.get_ui_config(ctx)
        product_skus: list[dict[str, Any]] = []
        blog_slugs: list[dict[str, Any]] = []
        with company_session(ctx) as conn:
            if ctx.has_module(ModuleKey.COMMERCE):
                prod_rows = (
                    conn.execute(
                        text(
                            "SELECT sku, created_at FROM products "
                            "WHERE is_active = TRUE ORDER BY created_at DESC"
                        )
                    )
                    .mappings()
                    .all()
                )
                product_skus = [
                    {"sku": str(r["sku"]), "updated_at": r["created_at"].isoformat()}
                    for r in prod_rows
                ]
            if ctx.has_module(ModuleKey.BLOG):
                blog_rows = (
                    conn.execute(
                        text(
                            "SELECT slug, published_at FROM blog_posts "
                            "WHERE is_published = TRUE ORDER BY published_at DESC"
                        )
                    )
                    .mappings()
                    .all()
                )
                blog_slugs = [
                    {"slug": str(r["slug"]), "published_at": r["published_at"].isoformat()}
                    for r in blog_rows
                ]
        return {
            "company_slug": ctx.slug,
            "brand_name": ui["brand_name"],
            "updated_at": ui["updated_at"],
            "product_skus": product_skus,
            "blog_slugs": blog_slugs,
        }

    def update_config(
        self,
        ctx: CompanyContext,
        payload: dict[str, Any],
        actor_email: str = "system",
        actor_role: str = "",
    ) -> dict[str, Any]:
        expected_version = payload.get("version_lock")
        params: dict[str, Any] = {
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
        }
        where_sql = "WHERE company_id = :cid"
        if expected_version is not None:
            where_sql += " AND version_lock = :expected_version"
            params["expected_version"] = int(expected_version)

        with company_session(ctx) as conn:
            res = conn.execute(
                text(
                    "UPDATE workspace_ui_configs SET brand_name = :brand, tagline = :tag, "
                    "accent_color = :acc, surface_theme = :thm, seo_title = :st, "
                    "seo_description = :sd, seo_keywords = :sk, "
                    "header_menu_json = CAST(:menu AS jsonb), "
                    "homepage_blocks_json = CAST(:blocks AS jsonb), "
                    "sidebar_items_json = CAST(:side AS jsonb), "
                    "dashboard_panels_json = CAST(:pan AS jsonb), "
                    "version_lock = version_lock + 1, updated_at = NOW() "
                    f"{where_sql}"
                ),
                params,
            )
            if res.rowcount == 0:
                current_row = (
                    conn.execute(
                        text(
                            "SELECT version_lock FROM workspace_ui_configs WHERE company_id = :cid"
                        ),
                        {"cid": ctx.company_id},
                    )
                    .mappings()
                    .first()
                )
                if current_row:
                    raise ConflictError(
                        f"Stale record version: expected v{expected_version}, "
                        f"current v{int(current_row['version_lock'])} — reload and retry"
                    )
                raise NotFoundError("Workspace UI config not found")
            SqlAlchemyAuditRepository().record_event(
                ctx=ctx,
                actor_email=actor_email,
                actor_role=actor_role,
                action="workspace.layout_updated",
                resource_type="workspace_ui_config",
                resource_id=str(ctx.company_id),
                metadata={
                    "brand_name": payload["brand_name"],
                    "accent_color": payload.get("accent_color", DEFAULT_ACCENT_COLOR),
                    "surface_theme": payload.get("surface_theme", DEFAULT_SURFACE_THEME),
                },
                branch_id=None,
                conn=conn,
            )
        return self.get_config(ctx)
