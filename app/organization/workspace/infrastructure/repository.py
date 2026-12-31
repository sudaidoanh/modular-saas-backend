from __future__ import annotations

import json
from typing import Any
from uuid import uuid4

from sqlalchemy import Connection, text

from app.organization.audit.infrastructure.repository import SqlAlchemyAuditRepository
from app.shared_kernel.domain.constants import (
    DEFAULT_ACCENT_COLOR,
    DEFAULT_SURFACE_THEME,
    ModuleKey,
)
from app.shared_kernel.domain.exceptions import ConflictError, NotFoundError
from app.shared_kernel.domain.rules import (
    WORKSPACE_TRANSLATION_FIELDS,
    normalize_translations,
    parse_translations_json,
)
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
                "logo_url": row["logo_url"],
                "seo_title": row["seo_title"] or f"{row['brand_name']} — Portal",
                "seo_description": row["seo_description"] or row["tagline"],
                "seo_keywords": row["seo_keywords"] or ctx.industry,
                "header_menu": row["header_menu_json"],
                "homepage_blocks": row["homepage_blocks_json"],
                "sidebar_items": row["sidebar_items_json"],
                "dashboard_panels": row["dashboard_panels_json"],
                "show_storefront_sidebar": bool(row["show_storefront_sidebar"]),
                "storefront_sidebar": row["storefront_sidebar_json"] or [],
                "custom_pages": row["custom_pages_json"] or [],
                "home_featured_limit": int(row["home_featured_limit"]),
                "home_blog_limit": int(row["home_blog_limit"]),
                "home_lookup_limit": int(row["home_lookup_limit"]),
                "translations": parse_translations_json(row["translations_json"]),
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
        custom_page_slugs = [
            {"slug": str(p["slug"]), "updated_at": ui["updated_at"]}
            for p in (ui.get("custom_pages") or [])
            if isinstance(p, dict) and p.get("published", True) is True and p.get("slug")
        ]
        return {
            "company_slug": ctx.slug,
            "brand_name": ui["brand_name"],
            "updated_at": ui["updated_at"],
            "product_skus": product_skus,
            "blog_slugs": blog_slugs,
            "custom_page_slugs": custom_page_slugs,
        }

    def update_config(
        self,
        ctx: CompanyContext,
        payload: dict[str, Any],
        actor_email: str = "system",
        actor_role: str = "",
    ) -> dict[str, Any]:
        expected_version = payload.get("version_lock")
        set_clauses: list[str] = [
            "brand_name = :brand",
            "tagline = :tag",
            "accent_color = :acc",
            "surface_theme = :thm",
            "seo_title = :st",
            "seo_description = :sd",
            "seo_keywords = :sk",
            "header_menu_json = CAST(:menu AS jsonb)",
            "homepage_blocks_json = CAST(:blocks AS jsonb)",
            "sidebar_items_json = CAST(:side AS jsonb)",
            "dashboard_panels_json = CAST(:pan AS jsonb)",
        ]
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
        if "logo_url" in payload:
            set_clauses.append("logo_url = :logo_url")
            params["logo_url"] = payload["logo_url"]
        if "show_storefront_sidebar" in payload:
            set_clauses.append("show_storefront_sidebar = :show_sf_sb")
            params["show_sf_sb"] = bool(payload["show_storefront_sidebar"])
        if "storefront_sidebar" in payload:
            set_clauses.append("storefront_sidebar_json = CAST(:sf_sb AS jsonb)")
            params["sf_sb"] = json.dumps(payload.get("storefront_sidebar", []))
        if "custom_pages" in payload:
            set_clauses.append("custom_pages_json = CAST(:custom_pages AS jsonb)")
            params["custom_pages"] = json.dumps(payload.get("custom_pages", []))
        if "home_featured_limit" in payload:
            set_clauses.append("home_featured_limit = :hfl")
            params["hfl"] = int(payload["home_featured_limit"])
        if "home_blog_limit" in payload:
            set_clauses.append("home_blog_limit = :hbl")
            params["hbl"] = int(payload["home_blog_limit"])
        if "home_lookup_limit" in payload:
            set_clauses.append("home_lookup_limit = :hll")
            params["hll"] = int(payload["home_lookup_limit"])
        if "translations" in payload and payload["translations"] is not None:
            norm_trans = normalize_translations(
                payload["translations"], WORKSPACE_TRANSLATION_FIELDS
            )
            set_clauses.append("translations_json = CAST(:trans AS jsonb)")
            params["trans"] = json.dumps(norm_trans)

        set_clauses.extend(["version_lock = version_lock + 1", "updated_at = NOW()"])

        where_sql = "WHERE company_id = :cid"
        if expected_version is not None:
            where_sql += " AND version_lock = :expected_version"
            params["expected_version"] = int(expected_version)

        with company_session(ctx) as conn:
            res = conn.execute(
                text(f"UPDATE workspace_ui_configs SET {', '.join(set_clauses)} {where_sql}"),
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

    def update_logo_url(
        self,
        ctx: CompanyContext,
        logo_url: str,
        *,
        actor_email: str,
        actor_role: str = "",
    ) -> int:
        with company_session(ctx) as conn:
            row = (
                conn.execute(
                    text(
                        "UPDATE workspace_ui_configs "
                        "SET logo_url = :logo_url, version_lock = version_lock + 1, "
                        "updated_at = NOW() "
                        "WHERE company_id = :cid "
                        "RETURNING version_lock"
                    ),
                    {"logo_url": logo_url, "cid": ctx.company_id},
                )
                .mappings()
                .first()
            )
            if not row:
                raise NotFoundError("Workspace UI config not found")
            SqlAlchemyAuditRepository().record_event(
                ctx=ctx,
                actor_email=actor_email,
                actor_role=actor_role,
                action="workspace.logo_uploaded",
                resource_type="workspace_ui_config",
                resource_id=str(ctx.company_id),
                metadata={"logo_url": logo_url},
                branch_id=None,
                conn=conn,
            )
            return int(row["version_lock"])

    def ensure_default_workspace_config(
        self,
        ctx: CompanyContext,
        *,
        brand_name: str,
        tagline: str = "",
        conn: Connection | None = None,
    ) -> dict[str, Any]:
        is_fashion = ctx.industry == "fashion"
        is_tech = ctx.industry == "electronics"
        accent = "#C2410C" if is_fashion else ("#1D4ED8" if is_tech else DEFAULT_ACCENT_COLOR)
        clean_brand = brand_name.strip() or ctx.name
        clean_tagline = tagline.strip() or f"Modular {ctx.industry} enterprise portal"
        menu = [
            {"label": "Catalog", "href": "#catalog"},
            {"label": "Paid Lookup", "href": "#lookup"},
            {"label": "Journal & Blog", "href": "#blog"},
        ]
        blocks = [
            {
                "id": "hero",
                "type": "hero",
                "title": f"{clean_brand} — Modular Business Portal",
                "subtitle": (
                    f"Operating across multiple branches on isolated schema {ctx.schema_name} "
                    "with automated Accounting, HRM, Paid Lookup & 1% Monthly Platform Billing."
                ),
                "cta_label": "Browse Catalog",
                "enabled": True,
            },
            {
                "id": "announcement",
                "type": "announcement",
                "title": (
                    f"Plan: {ctx.plan_code.upper()} · Multi-Branch Commerce + Accounting + "
                    "Paid Lookup + Blog CMS"
                ),
                "subtitle": "",
                "cta_label": "",
                "enabled": True,
            },
            {
                "id": "featured",
                "type": "featured_products",
                "title": "Featured Products",
                "subtitle": "Orders automatically post double-entry journals & 1% commission.",
                "cta_label": "Add to Cart",
                "enabled": True,
            },
        ]
        sidebar = [
            {"id": "dashboard", "label": "Overview", "path": "/admin", "enabled": True},
            {"id": "kanban", "label": "Kanban Board", "path": "/admin/kanban", "enabled": True},
            {"id": "branches", "label": "Branches", "path": "/admin/branches", "enabled": True},
            {
                "id": "billing",
                "label": "Subscription & 1% Billing",
                "path": "/admin/billing",
                "enabled": True,
            },
            {
                "id": "catalog",
                "label": "Commerce Catalog",
                "path": "/admin/catalog",
                "enabled": True,
            },
            {"id": "orders", "label": "Orders & Refunds", "path": "/admin/orders", "enabled": True},
            {
                "id": "accounting",
                "label": "Accounting Ledger",
                "path": "/admin/accounting",
                "enabled": True,
            },
            {"id": "hrm", "label": "HRM & Staff", "path": "/admin/hrm", "enabled": True},
            {"id": "lookup", "label": "Paid Lookup", "path": "/admin/lookup", "enabled": True},
            {"id": "blog", "label": "Blog CMS", "path": "/admin/blog", "enabled": True},
            {
                "id": "builder",
                "label": "UI & SEO Builder",
                "path": "/admin/builder",
                "enabled": True,
            },
            {"id": "jobs", "label": "Async Jobs", "path": "/admin/jobs", "enabled": True},
            {
                "id": "isolation",
                "label": "Tenant Isolation",
                "path": "/admin/isolation",
                "enabled": True,
            },
        ]
        panels = [
            {"id": "revenue", "title": "Paid Commerce GMV", "enabled": True},
            {"id": "commission", "title": "1% Platform Fee (Due 1st)", "enabled": True},
            {"id": "branches", "title": "Active Branches & Staff", "enabled": True},
            {"id": "accounting", "title": "Balanced Ledger Journals", "enabled": True},
        ]
        storefront_sidebar = [
            {
                "id": "overview",
                "label": "Overview",
                "label_vi": "Tổng quan",
                "path": "/",
                "enabled": True,
            },
            {
                "id": "catalog",
                "label": "All Products",
                "label_vi": "Tất cả sản phẩm",
                "path": "/catalog",
                "enabled": True,
            },
            {
                "id": "lookup",
                "label": "Paid Lookup",
                "label_vi": "Tra cứu chứng thực",
                "path": "/lookup",
                "enabled": True,
            },
            {
                "id": "blog",
                "label": "Journal & Blog",
                "label_vi": "Tin tức & Blog",
                "path": "/blog",
                "enabled": True,
            },
            {
                "id": "my-portal",
                "label": "Customer Portal",
                "label_vi": "Cổng khách hàng",
                "path": "/my-portal",
                "enabled": True,
            },
        ]

        ws_translations = {
            "en": {
                "brand_name": clean_brand,
                "tagline": clean_tagline,
                "seo_title": f"{clean_brand} — Official Storefront, Lookup & Journal",
                "seo_description": (
                    f"Shop {clean_brand}, verify authentic serials via paid lookup, and read "
                    "official editorial updates."
                ),
                "seo_keywords": f"{ctx.industry}, {ctx.slug}, multi-branch commerce, lookup",
            },
            "vi": {
                "brand_name": clean_brand,
                "tagline": f"Cổng doanh nghiệp {ctx.industry} đa chi nhánh",
                "seo_title": f"{clean_brand} — Cửa hàng chính hãng, Tra cứu & Tin tức",
                "seo_description": (
                    f"Mua sắm tại {clean_brand}, tra cứu chứng thực sản phẩm có phí và đọc các "
                    "bài viết chính thức."
                ),
                "seo_keywords": f"{ctx.industry}, {ctx.slug}, thương mại đa chi nhánh, tra cứu",
            },
        }

        def _ensure(active_conn: Connection) -> dict[str, Any]:
            active_conn.execute(
                text(
                    "INSERT INTO workspace_ui_configs (id, company_id, brand_name, tagline, "
                    "accent_color, surface_theme, seo_title, seo_description, seo_keywords, "
                    "header_menu_json, homepage_blocks_json, sidebar_items_json, "
                    "dashboard_panels_json, storefront_sidebar_json, translations_json) "
                    "VALUES (:id, :cid, :b, :tag, :acc, :thm, :st, :sd, :sk, "
                    "CAST(:m AS jsonb), CAST(:blk AS jsonb), CAST(:sb AS jsonb), "
                    "CAST(:pan AS jsonb), CAST(:sfsb AS jsonb), CAST(:trans AS jsonb)) "
                    "ON CONFLICT (company_id) DO NOTHING"
                ),
                {
                    "id": uuid4(),
                    "cid": ctx.company_id,
                    "b": clean_brand,
                    "tag": clean_tagline,
                    "acc": accent,
                    "thm": DEFAULT_SURFACE_THEME,
                    "st": f"{clean_brand} — Official Storefront, Lookup & Journal",
                    "sd": (
                        f"Shop {clean_brand}, verify authentic serials via paid lookup, and read "
                        "official editorial updates."
                    ),
                    "sk": f"{ctx.industry}, {ctx.slug}, multi-branch commerce, lookup",
                    "m": json.dumps(menu),
                    "blk": json.dumps(blocks),
                    "sb": json.dumps(sidebar),
                    "pan": json.dumps(panels),
                    "sfsb": json.dumps(storefront_sidebar),
                    "trans": json.dumps(ws_translations),
                },
            )
            row = (
                active_conn.execute(
                    text("SELECT * FROM workspace_ui_configs WHERE company_id = :cid"),
                    {"cid": ctx.company_id},
                )
                .mappings()
                .one()
            )
            return {
                "company_id": str(row["company_id"]),
                "slug": ctx.slug,
                "brand_name": str(row["brand_name"]),
                "tagline": str(row["tagline"]),
                "accent_color": str(row["accent_color"]),
                "translations": parse_translations_json(row["translations_json"]),
                "version_lock": int(row["version_lock"]),
            }

        if conn is not None:
            return _ensure(conn)
        with company_session(ctx) as session_conn:
            return _ensure(session_conn)
