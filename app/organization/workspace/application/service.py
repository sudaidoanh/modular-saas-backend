from __future__ import annotations

from typing import Any

from app.modules.blog.infrastructure.repository import SqlAlchemyBlogRepository
from app.modules.commerce.infrastructure.repository import SqlAlchemyCommerceRepository
from app.modules.lookup.infrastructure.repository import SqlAlchemyLookupRepository
from app.organization.branches.infrastructure.repository import SqlAlchemyBranchRepository
from app.organization.workspace.infrastructure.repository import SqlAlchemyWorkspaceRepository
from app.shared_kernel.domain.constants import ModuleKey
from app.shared_kernel.domain.value_objects import CompanyContext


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
    ) -> dict[str, Any]:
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
            "ui_config": self._workspaces.get_config(ctx),
            "branches": self._branches.list_branches(ctx),
            "categories": (
                self._commerce.list_categories(ctx) if ctx.has_module(ModuleKey.COMMERCE) else []
            ),
            "products": (
                self._commerce.list_products(ctx, category_slug=category, branch_id=branch_id)
                if ctx.has_module(ModuleKey.COMMERCE)
                else []
            ),
            "blog_posts": (
                self._blog.list_posts(ctx, published_only=True)
                if ctx.has_module(ModuleKey.BLOG)
                else []
            ),
            "lookup_records": (
                self._lookup.list_public_previews(ctx) if ctx.has_module(ModuleKey.LOOKUP) else []
            ),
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
        return self._workspaces.update_config(
            ctx,
            payload,
            actor_email=actor_email,
            actor_role=actor_role,
        )
