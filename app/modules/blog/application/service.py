from __future__ import annotations

from typing import Any
from uuid import UUID

from app.modules.blog.infrastructure.repository import SqlAlchemyBlogRepository
from app.organization.workspace.infrastructure.repository import SqlAlchemyWorkspaceRepository
from app.shared_kernel.domain.value_objects import CompanyContext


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

    def get_post(self, ctx: CompanyContext, post_id: UUID) -> dict[str, Any]:
        return self._blog.get_post(ctx, post_id)

    def get_public_blog_post_detail(self, ctx: CompanyContext, slug: str) -> dict[str, Any]:
        post = self._blog.get_published_post_by_slug(ctx, slug)
        ui_config = self._workspaces.get_ui_config(ctx)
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
