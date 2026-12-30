from __future__ import annotations

import json
import re
import time
import urllib.error
from typing import Any

from app.modules.blog.infrastructure.repository import SqlAlchemyBlogRepository
from app.modules.commerce.infrastructure.repository import SqlAlchemyCommerceRepository
from app.modules.lookup.infrastructure.repository import SqlAlchemyLookupRepository
from app.organization.branches.infrastructure.repository import SqlAlchemyBranchRepository
from app.organization.workspace.infrastructure.repository import SqlAlchemyWorkspaceRepository
from app.shared_kernel.domain.constants import ModuleKey, StorageBucketKind
from app.shared_kernel.domain.exceptions import NotFoundError, ValidationError
from app.shared_kernel.domain.rules import (
    WORKSPACE_TRANSLATION_FIELDS,
    apply_localized_blog_post,
    apply_localized_fields,
    normalize_translations,
    resolve_locale,
)
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext
from app.shared_kernel.infrastructure.cloud.factory import CloudServices
from app.shared_kernel.infrastructure.security.sanitizers import (
    validate_logo_upload,
    validate_safe_url,
)

_WORKSPACE_FIELDS: tuple[str, ...] = (
    "brand_name",
    "tagline",
    "seo_title",
    "seo_description",
    "seo_keywords",
)
_BRANCH_FIELDS: tuple[str, ...] = ("name", "description", "address")
_CATEGORY_FIELDS: tuple[str, ...] = ("name", "description")
_PRODUCT_FIELDS: tuple[str, ...] = ("name", "description", "seo_title", "seo_description")
_LOOKUP_FIELDS: tuple[str, ...] = ("subject_name", "summary", "description")
_ALLOWED_LOGO_CONTENT_TYPES: frozenset[str] = frozenset(
    {"image/png", "image/jpeg", "image/webp", "image/svg+xml"}
)


def _sanitize_nav_list(raw_items: Any, field_prefix: str) -> Any:
    if not isinstance(raw_items, list):
        return raw_items
    clean_items: list[Any] = []
    for item in raw_items:
        if isinstance(item, dict):
            copied = dict(item)
            for link_key in ("href", "path"):
                if link_key in copied and copied[link_key] is not None:
                    safe_link = validate_safe_url(
                        str(copied[link_key]),
                        f"{field_prefix}.{link_key}",
                        allow_relative=True,
                        allow_anchor=True,
                    )
                    copied[link_key] = safe_link or "#"
            clean_items.append(copied)
        else:
            clean_items.append(item)
    return clean_items


class WorkspaceApplicationService:
    def __init__(
        self,
        workspaces: SqlAlchemyWorkspaceRepository | None = None,
        branches: SqlAlchemyBranchRepository | None = None,
        commerce: SqlAlchemyCommerceRepository | None = None,
        blog: SqlAlchemyBlogRepository | None = None,
        lookup: SqlAlchemyLookupRepository | None = None,
    ) -> None:
        self._workspaces = workspaces or SqlAlchemyWorkspaceRepository()
        self._branches = branches or SqlAlchemyBranchRepository()
        self._commerce = commerce or SqlAlchemyCommerceRepository()
        self._blog = blog or SqlAlchemyBlogRepository()
        self._lookup = lookup or SqlAlchemyLookupRepository()

    def get_public_portal(
        self,
        ctx: CompanyContext,
        cloud_provider: str,
        category: str | None = None,
        branch_id: str | None = None,
        *,
        lang: str | None = None,
        accept_language: str | None = None,
        apply_home_limits: bool = False,
    ) -> dict[str, Any]:
        resolved_lang = resolve_locale(lang, accept_language)
        raw_ui = self._workspaces.get_config(ctx)
        ui_config = apply_localized_fields(raw_ui, resolved_lang, _WORKSPACE_FIELDS)

        branches = [
            apply_localized_fields(b, resolved_lang, _BRANCH_FIELDS)
            for b in self._branches.list_branches(ctx)
        ]

        categories: list[dict[str, Any]] = []
        products: list[dict[str, Any]] = []
        total_products = 0
        if ctx.has_module(ModuleKey.COMMERCE):
            categories = [
                apply_localized_fields(c, resolved_lang, _CATEGORY_FIELDS)
                for c in self._commerce.list_categories(ctx)
            ]
            if apply_home_limits:
                featured_limit = max(1, min(24, int(raw_ui.get("home_featured_limit", 4))))
                raw_products, total_products = self._commerce.list_products_paginated(
                    ctx,
                    category_slug=category,
                    branch_id=branch_id,
                    active_only=True,
                    page=1,
                    page_size=featured_limit,
                )
            else:
                raw_products = self._commerce.list_products(
                    ctx, category_slug=category, branch_id=branch_id
                )
                total_products = len(raw_products)
            products = [
                apply_localized_fields(p, resolved_lang, _PRODUCT_FIELDS) for p in raw_products
            ]

        blog_posts: list[dict[str, Any]] = []
        total_blog_posts = 0
        if ctx.has_module(ModuleKey.BLOG):
            if apply_home_limits:
                blog_limit = max(1, min(24, int(raw_ui.get("home_blog_limit", 3))))
                raw_posts, total_blog_posts = self._blog.list_posts_paginated(
                    ctx,
                    published_only=True,
                    page=1,
                    page_size=blog_limit,
                )
            else:
                raw_posts = self._blog.list_posts(ctx, published_only=True)
                total_blog_posts = len(raw_posts)
            blog_posts = [apply_localized_blog_post(p, resolved_lang) for p in raw_posts]

        lookup_records: list[dict[str, Any]] = []
        total_lookup_records = 0
        if ctx.has_module(ModuleKey.LOOKUP):
            if apply_home_limits:
                lookup_limit = max(1, min(24, int(raw_ui.get("home_lookup_limit", 3))))
                raw_lookups, total_lookup_records = self._lookup.list_public_previews_paginated(
                    ctx,
                    page=1,
                    page_size=lookup_limit,
                )
            else:
                raw_lookups = self._lookup.list_public_previews(ctx)
                total_lookup_records = len(raw_lookups)
            lookup_records = [
                apply_localized_fields(r, resolved_lang, _LOOKUP_FIELDS) for r in raw_lookups
            ]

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
            "cloud_provider": cloud_provider,
            "locale": resolved_lang,
            "ui_config": ui_config,
            "branches": branches,
            "categories": categories,
            "products": products,
            "total_products": total_products,
            "blog_posts": blog_posts,
            "total_blog_posts": total_blog_posts,
            "lookup_records": lookup_records,
            "total_lookup_records": total_lookup_records,
        }

    def get_sitemap_data(self, ctx: CompanyContext) -> dict[str, Any]:
        return self._workspaces.get_sitemap_data(ctx)

    def get_layout(self, ctx: CompanyContext) -> dict[str, Any]:
        return self._workspaces.get_config(ctx)

    def update_layout(
        self,
        ctx: CompanyContext,
        payload: dict[str, Any],
        actor_email: str,
        actor_role: str,
    ) -> dict[str, Any]:
        sanitized = dict(payload)
        if "header_menu" in sanitized:
            sanitized["header_menu"] = _sanitize_nav_list(sanitized["header_menu"], "header_menu")
        if "storefront_sidebar" in sanitized:
            sanitized["storefront_sidebar"] = _sanitize_nav_list(
                sanitized["storefront_sidebar"], "storefront_sidebar"
            )
        if "logo_url" in sanitized:
            sanitized["logo_url"] = validate_safe_url(
                sanitized["logo_url"], "logo_url", allow_relative=True
            )
        for limit_key in ("home_featured_limit", "home_blog_limit", "home_lookup_limit"):
            if limit_key in sanitized and sanitized[limit_key] is not None:
                val = int(sanitized[limit_key])
                if val < 1 or val > 24:
                    raise ValidationError(f"{limit_key} must be between 1 and 24")
                sanitized[limit_key] = val
        if "translations" in sanitized and sanitized["translations"] is not None:
            sanitized["translations"] = normalize_translations(
                sanitized["translations"], WORKSPACE_TRANSLATION_FIELDS
            )
        return self._workspaces.update_config(
            ctx,
            sanitized,
            actor_email=actor_email,
            actor_role=actor_role,
        )

    def upload_logo(
        self,
        ctx: CompanyContext,
        principal: AuthPrincipal,
        raw_bytes: bytes,
        filename: str | None,
        content_type: str | None,
        cloud: CloudServices,
    ) -> dict[str, Any]:
        ext, canonical_ct = validate_logo_upload(raw_bytes, filename, content_type)
        logo_key = f"{ctx.slug}/branding/logo.{ext}"
        meta_key = f"{ctx.slug}/branding/logo.meta.json"
        cloud.storage.put_object(
            StorageBucketKind.UPLOADS.value,
            logo_key,
            raw_bytes,
            content_type=canonical_ct,
        )
        meta_bytes = json.dumps({"key": logo_key, "content_type": canonical_ct}).encode("utf-8")
        cloud.storage.put_object(
            StorageBucketKind.UPLOADS.value,
            meta_key,
            meta_bytes,
            content_type="application/json",
        )
        logo_url = f"/api/public/workspace/logo?company={ctx.slug}&v={int(time.time())}"
        role = principal.role_for_company(ctx.slug)
        version_lock = self._workspaces.update_logo_url(
            ctx,
            logo_url,
            actor_email=principal.email,
            actor_role=role.value if role else "",
        )
        return {
            "logo_url": logo_url,
            "content_type": canonical_ct,
            "version_lock": version_lock,
        }

    def get_logo(self, ctx: CompanyContext, cloud: CloudServices) -> tuple[bytes, str]:
        meta_key = f"{ctx.slug}/branding/logo.meta.json"
        expected_key_re = rf"{re.escape(ctx.slug)}/branding/logo\.(png|jpg|webp|svg)"
        try:
            meta_raw = cloud.storage.get_object(StorageBucketKind.UPLOADS.value, meta_key)
            meta = json.loads(meta_raw.decode("utf-8"))
            if not isinstance(meta, dict):
                raise NotFoundError("Workspace logo not found")
            logo_key = meta.get("key")
            content_type = meta.get("content_type")
            if (
                not isinstance(logo_key, str)
                or not isinstance(content_type, str)
                or re.fullmatch(expected_key_re, logo_key) is None
                or content_type not in _ALLOWED_LOGO_CONTENT_TYPES
            ):
                raise NotFoundError("Workspace logo not found")
            raw_bytes = cloud.storage.get_object(StorageBucketKind.UPLOADS.value, logo_key)
        except NotFoundError:
            raise
        except (FileNotFoundError, OSError, urllib.error.HTTPError, KeyError, ValueError) as exc:
            raise NotFoundError("Workspace logo not found") from exc
        return raw_bytes, content_type
