from __future__ import annotations

from typing import Any
from uuid import UUID

from app.modules.blog.infrastructure.repository import SqlAlchemyBlogRepository
from app.organization.workspace.infrastructure.repository import SqlAlchemyWorkspaceRepository
from app.shared_kernel.domain.rules import (
    apply_localized_blog_post,
    apply_localized_fields,
    resolve_locale,
)
from app.shared_kernel.domain.value_objects import CompanyContext

_WORKSPACE_LOCALIZED_FIELDS: tuple[str, ...] = (
    "brand_name",
    "tagline",
    "seo_title",
    "seo_description",
    "seo_keywords",
)


class BlogApplicationService:
    def __init__(
        self,
        blog: SqlAlchemyBlogRepository | None = None,
        workspaces: SqlAlchemyWorkspaceRepository | None = None,
    ) -> None:
        self._blog = blog or SqlAlchemyBlogRepository()
        self._workspaces = workspaces or SqlAlchemyWorkspaceRepository()

    def list_posts(
        self, ctx: CompanyContext, *, published_only: bool = True
    ) -> list[dict[str, Any]]:
        return self._blog.list_posts(ctx, published_only=published_only)

    def list_posts_paginated(
        self,
        ctx: CompanyContext,
        *,
        published_only: bool = False,
        is_published: bool | None = None,
        q: str | None = None,
        page: int = 1,
        page_size: int = 50,
        lang: str | None = None,
        accept_language: str | None = None,
        localize: bool = False,
    ) -> tuple[list[dict[str, Any]], int]:
        items, total = self._blog.list_posts_paginated(
            ctx,
            published_only=published_only,
            is_published=is_published,
            q=q,
            page=page,
            page_size=page_size,
        )
        if localize:
            resolved = resolve_locale(lang, accept_language)
            items = [apply_localized_blog_post(item, resolved) for item in items]
        return items, total

    def get_post(self, ctx: CompanyContext, post_id: UUID) -> dict[str, Any]:
        return self._blog.get_post(ctx, post_id)

    def get_public_blog_post_detail(
        self,
        ctx: CompanyContext,
        slug: str,
        *,
        lang: str | None = None,
        accept_language: str | None = None,
    ) -> dict[str, Any]:
        resolved = resolve_locale(lang, accept_language)
        post = apply_localized_blog_post(
            self._blog.get_published_post_by_slug(ctx, slug),
            resolved,
        )
        ui_config = apply_localized_fields(
            self._workspaces.get_ui_config(ctx),
            resolved,
            _WORKSPACE_LOCALIZED_FIELDS,
        )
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
            "ui_config": ui_config,
            "post": post,
        }

    def create_post(self, ctx: CompanyContext, data: dict[str, Any]) -> dict[str, Any]:
        return self._blog.create_post(ctx, data)

    def update_post(
        self, ctx: CompanyContext, post_id: UUID, data: dict[str, Any]
    ) -> dict[str, Any]:
        return self._blog.update_post(ctx, post_id, data)

    def delete_post(self, ctx: CompanyContext, post_id: UUID) -> None:
        self._blog.delete_post(ctx, post_id)
