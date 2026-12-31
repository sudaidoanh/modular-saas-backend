from __future__ import annotations

import json
import re
import time
import urllib.error
from typing import Any

from app.modules.blog.public import list_published_blog_posts_for_portal
from app.modules.commerce.public import (
    list_public_categories,
    list_public_products_for_portal,
)
from app.modules.lookup.public import list_public_lookup_records_for_portal
from app.organization.branches.public import list_branches
from app.organization.workspace.domain.rules import (
    filter_published_custom_pages,
    localize_custom_page,
    sanitize_workspace_layout_payload,
)
from app.organization.workspace.infrastructure.repository import SqlAlchemyWorkspaceRepository
from app.shared_kernel.domain.constants import ModuleKey, StorageBucketKind
from app.shared_kernel.domain.exceptions import NotFoundError
from app.shared_kernel.domain.rules import (
    WORKSPACE_TRANSLATION_FIELDS,
    apply_localized_blog_post,
    apply_localized_fields,
    normalize_translations,
    resolve_locale,
)
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext
from app.shared_kernel.infrastructure.cache.cache_service import cache_service
from app.shared_kernel.infrastructure.cloud.factory import CloudServices
from app.shared_kernel.infrastructure.config import get_settings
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


class WorkspaceApplicationService:
    def __init__(
        self,
        workspaces: SqlAlchemyWorkspaceRepository | None = None,
    ) -> None:
        self._workspaces = workspaces or SqlAlchemyWorkspaceRepository()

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
        locale_seg = resolved_lang or "default"
        if category is None and branch_id is None and apply_home_limits:
            cache_key = f"{ctx.company_id}:{locale_seg}"
        else:
            mode = "home" if apply_home_limits else "full"
            cache_key = f"{ctx.company_id}:{locale_seg}:{mode}:{category or '_'}:{branch_id or '_'}"

        cached = cache_service.get_json("public_portal", cache_key)
        if isinstance(cached, dict):
            return {**cached, "cloud_provider": cloud_provider}

        raw_ui = self._workspaces.get_config(ctx)
        ui_config = apply_localized_fields(raw_ui, resolved_lang, _WORKSPACE_FIELDS)
        ui_config["custom_pages"] = filter_published_custom_pages(ui_config.get("custom_pages"))

        branches = [
            apply_localized_fields(b, resolved_lang, _BRANCH_FIELDS) for b in list_branches(ctx)
        ]

        categories: list[dict[str, Any]] = []
        products: list[dict[str, Any]] = []
        total_products = 0
        if ctx.has_module(ModuleKey.COMMERCE):
            categories = [
                apply_localized_fields(c, resolved_lang, _CATEGORY_FIELDS)
                for c in list_public_categories(ctx)
            ]
            featured_limit = (
                max(1, min(24, int(raw_ui.get("home_featured_limit", 4))))
                if apply_home_limits
                else None
            )
            raw_products, total_products = list_public_products_for_portal(
                ctx,
                category_slug=category,
                branch_id=branch_id,
                active_only=apply_home_limits,
                limit=featured_limit,
            )
            products = [
                apply_localized_fields(p, resolved_lang, _PRODUCT_FIELDS) for p in raw_products
            ]

        blog_posts: list[dict[str, Any]] = []
        total_blog_posts = 0
        if ctx.has_module(ModuleKey.BLOG):
            blog_limit = (
                max(1, min(24, int(raw_ui.get("home_blog_limit", 3))))
                if apply_home_limits
                else None
            )
            raw_posts, total_blog_posts = list_published_blog_posts_for_portal(
                ctx,
                limit=blog_limit,
            )
            blog_posts = [apply_localized_blog_post(p, resolved_lang) for p in raw_posts]

        lookup_records: list[dict[str, Any]] = []
        total_lookup_records = 0
        if ctx.has_module(ModuleKey.LOOKUP):
            lookup_limit = (
                max(1, min(24, int(raw_ui.get("home_lookup_limit", 3))))
                if apply_home_limits
                else None
            )
            raw_lookups, total_lookup_records = list_public_lookup_records_for_portal(
                ctx,
                limit=lookup_limit,
            )
            lookup_records = [
                apply_localized_fields(r, resolved_lang, _LOOKUP_FIELDS) for r in raw_lookups
            ]

        payload = {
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
        cache_service.set_json(
            "public_portal",
            cache_key,
            payload,
            ttl_seconds=get_settings().cache_ttl_portal_seconds,
        )
        return payload

    def get_sitemap_data(self, ctx: CompanyContext) -> dict[str, Any]:
        return self._workspaces.get_sitemap_data(ctx)

    def get_public_custom_page(
        self,
        ctx: CompanyContext,
        slug: str,
        *,
        cloud_provider: str,
        lang: str | None = None,
        accept_language: str | None = None,
    ) -> dict[str, Any]:
        resolved_lang = resolve_locale(lang, accept_language)
        raw_ui = self._workspaces.get_config(ctx)
        published_pages = filter_published_custom_pages(raw_ui.get("custom_pages"))
        normalized_slug = slug.strip().lower()
        matched = next(
            (
                p
                for p in published_pages
                if str(p.get("slug", "")).strip().lower() == normalized_slug
            ),
            None,
        )
        if matched is None:
            raise NotFoundError(f"Custom page '{slug}' not found")

        ui_config = apply_localized_fields(raw_ui, resolved_lang, _WORKSPACE_FIELDS)
        ui_config["custom_pages"] = published_pages

        branches = [
            apply_localized_fields(b, resolved_lang, _BRANCH_FIELDS) for b in list_branches(ctx)
        ]
        categories: list[dict[str, Any]] = []
        products: list[dict[str, Any]] = []
        if ctx.has_module(ModuleKey.COMMERCE):
            categories = [
                apply_localized_fields(c, resolved_lang, _CATEGORY_FIELDS)
                for c in list_public_categories(ctx)
            ]
            raw_products, _total = list_public_products_for_portal(ctx, active_only=True)
            products = [
                apply_localized_fields(p, resolved_lang, _PRODUCT_FIELDS) for p in raw_products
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
            "page": localize_custom_page(matched, resolved_lang),
            "branches": branches,
            "categories": categories,
            "products": products,
        }

    def get_layout(self, ctx: CompanyContext) -> dict[str, Any]:
        return self._workspaces.get_config(ctx)

    def update_layout(
        self,
        ctx: CompanyContext,
        payload: dict[str, Any],
        actor_email: str,
        actor_role: str,
    ) -> dict[str, Any]:
        sanitized = sanitize_workspace_layout_payload(payload, url_validator=validate_safe_url)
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
