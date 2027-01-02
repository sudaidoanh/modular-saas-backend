from __future__ import annotations

from typing import Any
from uuid import uuid4

from sqlalchemy import Connection, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.modules.blog.public import list_public_sitemap_posts
from app.modules.commerce.public import list_public_sitemap_products
from app.organization.audit.public import record_audit_event
from app.organization.workspace.infrastructure.models import WorkspaceUiConfigModel
from app.shared_kernel.domain.constants import (
    DEFAULT_ACCENT_COLOR,
    DEFAULT_SURFACE_THEME,
    ModuleKey,
)
from app.shared_kernel.domain.exceptions import ConflictError, NotFoundError
from app.shared_kernel.domain.ports import TransactionHandle
from app.shared_kernel.domain.rules import (
    WORKSPACE_TRANSLATION_FIELDS,
    normalize_translations,
    parse_translations_json,
)
from app.shared_kernel.domain.value_objects import CompanyContext
from app.shared_kernel.infrastructure.cache.cache_service import (
    cache_service,
    invalidate_after_commit,
)
from app.shared_kernel.infrastructure.config import get_settings
from app.shared_kernel.infrastructure.db.orm import orm_session
from app.shared_kernel.infrastructure.db.session import (
    company_read_only_session,
    company_session,
    narrow_connection,
)


class SqlAlchemyWorkspaceRepository:
    @staticmethod
    def _serialize_config(ctx: CompanyContext, model: WorkspaceUiConfigModel) -> dict[str, Any]:
        return {
            "company_id": str(model.company_id),
            "slug": ctx.slug,
            "industry": ctx.industry,
            "schema_name": ctx.schema_name,
            "brand_name": str(model.brand_name),
            "tagline": str(model.tagline),
            "accent_color": str(model.accent_color),
            "surface_theme": str(model.surface_theme),
            "logo_url": model.logo_url,
            "seo_title": str(model.seo_title) or f"{model.brand_name} — Portal",
            "seo_description": str(model.seo_description) or str(model.tagline),
            "seo_keywords": str(model.seo_keywords) or ctx.industry,
            "header_menu": list(model.header_menu_json) if model.header_menu_json else [],
            "homepage_blocks": (
                list(model.homepage_blocks_json) if model.homepage_blocks_json else []
            ),
            "sidebar_items": list(model.sidebar_items_json) if model.sidebar_items_json else [],
            "dashboard_panels": (
                list(model.dashboard_panels_json) if model.dashboard_panels_json else []
            ),
            "show_storefront_sidebar": bool(model.show_storefront_sidebar),
            "storefront_sidebar": (
                list(model.storefront_sidebar_json) if model.storefront_sidebar_json else []
            ),
            "custom_pages": list(model.custom_pages_json) if model.custom_pages_json else [],
            "home_featured_limit": int(model.home_featured_limit),
            "home_blog_limit": int(model.home_blog_limit),
            "home_lookup_limit": int(model.home_lookup_limit),
            "translations": parse_translations_json(model.translations_json),
            "version_lock": int(model.version_lock),
            "updated_at": model.updated_at.isoformat(),
        }

    def get_config(
        self,
        ctx: CompanyContext,
        *,
        conn: TransactionHandle | None = None,
    ) -> dict[str, Any]:
        sa_conn = narrow_connection(conn)

        def _query(active_conn: Connection) -> dict[str, Any]:
            model = orm_session(active_conn).scalar(
                select(WorkspaceUiConfigModel).where(
                    WorkspaceUiConfigModel.company_id == ctx.company_id
                )
            )
            if model is None:
                raise NotFoundError("Workspace UI config not found")
            return self._serialize_config(ctx, model)

        if sa_conn is not None:
            return _query(sa_conn)
        cache_key = str(ctx.company_id)
        cached = cache_service.get_json("workspace", cache_key)
        if isinstance(cached, dict):
            return cached
        with company_read_only_session(ctx) as session_conn:
            result = _query(session_conn)
        cache_service.set_json(
            "workspace",
            cache_key,
            result,
            ttl_seconds=get_settings().cache_ttl_workspace_seconds,
        )
        return result

    def get_ui_config(self, ctx: CompanyContext) -> dict[str, Any]:
        return self.get_config(ctx)

    def get_sitemap_data(self, ctx: CompanyContext) -> dict[str, Any]:
        ui = self.get_ui_config(ctx)
        product_skus: list[dict[str, Any]] = []
        blog_slugs: list[dict[str, Any]] = []
        with company_read_only_session(ctx) as conn:
            if ctx.has_module(ModuleKey.COMMERCE):
                product_skus = list_public_sitemap_products(ctx, conn=conn)
            if ctx.has_module(ModuleKey.BLOG):
                blog_slugs = list_public_sitemap_posts(ctx, conn=conn)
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
        values: dict[str, Any] = {
            "brand_name": payload["brand_name"],
            "tagline": payload.get("tagline", ""),
            "accent_color": payload.get("accent_color", DEFAULT_ACCENT_COLOR),
            "surface_theme": payload.get("surface_theme", DEFAULT_SURFACE_THEME),
            "seo_title": payload.get("seo_title", ""),
            "seo_description": payload.get("seo_description", ""),
            "seo_keywords": payload.get("seo_keywords", ""),
            "header_menu_json": list(payload.get("header_menu", [])),
            "homepage_blocks_json": list(payload.get("homepage_blocks", [])),
            "sidebar_items_json": list(payload.get("sidebar_items", [])),
            "dashboard_panels_json": list(payload.get("dashboard_panels", [])),
        }
        if "logo_url" in payload:
            values["logo_url"] = payload["logo_url"]
        if "show_storefront_sidebar" in payload:
            values["show_storefront_sidebar"] = bool(payload["show_storefront_sidebar"])
        if "storefront_sidebar" in payload:
            values["storefront_sidebar_json"] = list(payload.get("storefront_sidebar", []))
        if "custom_pages" in payload:
            values["custom_pages_json"] = list(payload.get("custom_pages", []))
        if "home_featured_limit" in payload:
            values["home_featured_limit"] = int(payload["home_featured_limit"])
        if "home_blog_limit" in payload:
            values["home_blog_limit"] = int(payload["home_blog_limit"])
        if "home_lookup_limit" in payload:
            values["home_lookup_limit"] = int(payload["home_lookup_limit"])
        if "translations" in payload and payload["translations"] is not None:
            values["translations_json"] = normalize_translations(
                payload["translations"], WORKSPACE_TRANSLATION_FIELDS
            )

        stmt = update(WorkspaceUiConfigModel).where(
            WorkspaceUiConfigModel.company_id == ctx.company_id
        )
        if expected_version is not None:
            stmt = stmt.where(WorkspaceUiConfigModel.version_lock == int(expected_version))

        with company_session(ctx) as conn:
            db = orm_session(conn)
            updated = db.scalar(
                stmt.values(
                    **values,
                    version_lock=WorkspaceUiConfigModel.version_lock + 1,
                    updated_at=func.now(),
                ).returning(WorkspaceUiConfigModel)
            )
            if updated is None:
                current_version = db.scalar(
                    select(WorkspaceUiConfigModel.version_lock).where(
                        WorkspaceUiConfigModel.company_id == ctx.company_id
                    )
                )
                if current_version is not None:
                    raise ConflictError(
                        f"Stale record version: expected v{expected_version}, "
                        f"current v{int(current_version)} — reload and retry"
                    )
                raise NotFoundError("Workspace UI config not found")

            record_audit_event(
                ctx,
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
            result = self._serialize_config(ctx, updated)
        cache_service.delete("workspace", str(ctx.company_id))
        cache_service.delete_pattern("public_portal", f"{ctx.company_id}:*")
        return result

    def update_logo_url(
        self,
        ctx: CompanyContext,
        logo_url: str,
        *,
        actor_email: str,
        actor_role: str = "",
    ) -> int:
        with company_session(ctx) as conn:
            new_version = orm_session(conn).scalar(
                update(WorkspaceUiConfigModel)
                .where(WorkspaceUiConfigModel.company_id == ctx.company_id)
                .values(
                    logo_url=logo_url,
                    version_lock=WorkspaceUiConfigModel.version_lock + 1,
                    updated_at=func.now(),
                )
                .returning(WorkspaceUiConfigModel.version_lock)
            )
            if new_version is None:
                raise NotFoundError("Workspace UI config not found")
            record_audit_event(
                ctx,
                actor_email=actor_email,
                actor_role=actor_role,
                action="workspace.logo_uploaded",
                resource_type="workspace_ui_config",
                resource_id=str(ctx.company_id),
                metadata={"logo_url": logo_url},
                branch_id=None,
                conn=conn,
            )
            version = int(new_version)
        cache_service.delete("workspace", str(ctx.company_id))
        cache_service.delete_pattern("public_portal", f"{ctx.company_id}:*")
        return version

    def ensure_default_workspace_config(
        self,
        ctx: CompanyContext,
        *,
        brand_name: str,
        tagline: str = "",
        conn: TransactionHandle | None = None,
    ) -> dict[str, Any]:
        sa_conn = narrow_connection(conn)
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
            db = orm_session(active_conn)
            db.execute(
                pg_insert(WorkspaceUiConfigModel)
                .values(
                    id=uuid4(),
                    company_id=ctx.company_id,
                    brand_name=clean_brand,
                    tagline=clean_tagline,
                    accent_color=accent,
                    surface_theme=DEFAULT_SURFACE_THEME,
                    seo_title=f"{clean_brand} — Official Storefront, Lookup & Journal",
                    seo_description=(
                        f"Shop {clean_brand}, verify authentic serials via paid lookup, and read "
                        "official editorial updates."
                    ),
                    seo_keywords=f"{ctx.industry}, {ctx.slug}, multi-branch commerce, lookup",
                    header_menu_json=menu,
                    homepage_blocks_json=blocks,
                    sidebar_items_json=sidebar,
                    dashboard_panels_json=panels,
                    storefront_sidebar_json=storefront_sidebar,
                    translations_json=ws_translations,
                )
                .on_conflict_do_nothing(index_elements=[WorkspaceUiConfigModel.company_id])
            )
            row = db.scalars(
                select(WorkspaceUiConfigModel).where(
                    WorkspaceUiConfigModel.company_id == ctx.company_id
                )
            ).one()
            return {
                "company_id": str(row.company_id),
                "slug": ctx.slug,
                "brand_name": str(row.brand_name),
                "tagline": str(row.tagline),
                "accent_color": str(row.accent_color),
                "translations": parse_translations_json(row.translations_json),
                "version_lock": int(row.version_lock),
            }

        if sa_conn is not None:
            result = _ensure(sa_conn)
            invalidate_after_commit(
                sa_conn,
                delete=("workspace", str(ctx.company_id)),
                delete_pattern=("public_portal", f"{ctx.company_id}:*"),
            )
            return result
        with company_session(ctx) as session_conn:
            result = _ensure(session_conn)
        cache_service.delete("workspace", str(ctx.company_id))
        cache_service.delete_pattern("public_portal", f"{ctx.company_id}:*")
        return result
