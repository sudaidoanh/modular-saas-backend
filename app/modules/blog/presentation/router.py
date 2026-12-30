from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.shared_kernel.domain.constants import ModuleKey, Permission
from app.shared_kernel.domain.exceptions import (
    ConflictError,
    DomainError,
    NotFoundError,
    ValidationError,
)
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext
from app.shared_kernel.infrastructure.db.session import company_session
from app.shared_kernel.presentation.dependencies import (
    require_company_permission,
    require_module_enabled,
)
from app.shared_kernel.presentation.exception_handlers import raise_http_from_domain

router = APIRouter(tags=["blog"])


class BlogPostCreateRequest(BaseModel):
    slug: str = Field(..., min_length=3, max_length=120)
    title: str = Field(..., min_length=3, max_length=180)
    excerpt: str = ""
    content_md: str = ""
    seo_title: str = ""
    seo_description: str = ""
    author_name: str = ""
    is_published: bool = True


class BlogPostUpdateRequest(BaseModel):
    title: str | None = Field(default=None, min_length=3, max_length=180)
    excerpt: str | None = None
    content_md: str | None = None
    seo_title: str | None = None
    seo_description: str | None = None
    is_published: bool | None = None


class SqlAlchemyBlogRepository:
    def list_posts(self, ctx: CompanyContext, published_only: bool = True) -> list[dict[str, Any]]:
        query = (
            "SELECT id, slug, title, excerpt, content_md, seo_title, seo_description, "
            "author_name, is_published, published_at FROM blog_posts "
        )
        if published_only:
            query += "WHERE is_published = TRUE "
        query += "ORDER BY published_at DESC"
        with company_session(ctx) as conn:
            rows = conn.execute(text(query)).mappings().all()
            return [
                {**dict(r), "id": str(r["id"]), "published_at": r["published_at"].isoformat()}
                for r in rows
            ]

    def get_published_post_by_slug(self, ctx: CompanyContext, slug: str) -> dict[str, Any]:
        with company_session(ctx) as conn:
            row = (
                conn.execute(
                    text(
                        "SELECT id, slug, title, excerpt, content_md, seo_title, seo_description, "
                        "author_name, is_published, published_at "
                        "FROM blog_posts "
                        "WHERE lower(slug) = lower(:slug) AND is_published = TRUE"
                    ),
                    {"slug": slug.strip()},
                )
                .mappings()
                .first()
            )
            if not row:
                raise NotFoundError(f"Blog post '{slug}' not found")
            return {
                **dict(row),
                "id": str(row["id"]),
                "published_at": row["published_at"].isoformat(),
            }

    def create_post(self, ctx: CompanyContext, data: dict[str, Any]) -> dict[str, Any]:
        pid = uuid4()
        try:
            with company_session(ctx) as conn:
                conn.execute(
                    text(
                        "INSERT INTO blog_posts (id, company_id, slug, title, excerpt, content_md, "
                        "seo_title, seo_description, author_name, is_published) "
                        "VALUES (:id, :cid, :slug, :title, :exc, :md, :st, :sd, :auth, :pub)"
                    ),
                    {
                        "id": pid,
                        "cid": ctx.company_id,
                        "slug": str(data["slug"]).strip().lower(),
                        "title": str(data["title"]).strip(),
                        "exc": str(data.get("excerpt", "")),
                        "md": str(data.get("content_md", "")),
                        "st": str(data.get("seo_title", "")) or str(data["title"]),
                        "sd": str(data.get("seo_description", "")) or str(data.get("excerpt", "")),
                        "auth": str(data.get("author_name", "")),
                        "pub": bool(data.get("is_published", True)),
                    },
                )
        except IntegrityError as exc:
            raise ConflictError(f"Blog slug '{data['slug']}' already exists") from exc
        return {**data, "id": str(pid)}

    def update_post(
        self, ctx: CompanyContext, post_id: UUID, data: dict[str, Any]
    ) -> dict[str, Any]:
        with company_session(ctx) as conn:
            existing = (
                conn.execute(
                    text(
                        "SELECT id, slug, title, excerpt, content_md, seo_title, seo_description, "
                        "author_name, is_published, published_at "
                        "FROM blog_posts WHERE id = :post_id"
                    ),
                    {"post_id": post_id},
                )
                .mappings()
                .first()
            )
            if not existing:
                raise NotFoundError("Blog post not found")

            set_clauses: list[str] = []
            params: dict[str, Any] = {"post_id": post_id}

            if data.get("title") is not None:
                clean_title = str(data["title"]).strip()
                if len(clean_title) < 3 or len(clean_title) > 180:
                    raise ValidationError("Blog title must be between 3 and 180 characters")
                set_clauses.append("title = :title_val")
                params["title_val"] = clean_title

            if data.get("excerpt") is not None:
                set_clauses.append("excerpt = :exc_val")
                params["exc_val"] = str(data["excerpt"])

            if data.get("content_md") is not None:
                set_clauses.append("content_md = :md_val")
                params["md_val"] = str(data["content_md"])

            if data.get("seo_title") is not None:
                clean_seo_title = str(data["seo_title"]).strip()
                if len(clean_seo_title) > 160:
                    raise ValidationError("seo_title must be at most 160 characters")
                set_clauses.append("seo_title = :st_val")
                params["st_val"] = clean_seo_title

            if data.get("seo_description") is not None:
                clean_seo_desc = str(data["seo_description"]).strip()
                if len(clean_seo_desc) > 300:
                    raise ValidationError("seo_description must be at most 300 characters")
                set_clauses.append("seo_description = :sd_val")
                params["sd_val"] = clean_seo_desc

            if data.get("is_published") is not None:
                set_clauses.append("is_published = :pub_val")
                params["pub_val"] = bool(data["is_published"])

            if not set_clauses:
                return {
                    **dict(existing),
                    "id": str(existing["id"]),
                    "published_at": existing["published_at"].isoformat(),
                }

            updated = (
                conn.execute(
                    text(
                        f"UPDATE blog_posts SET {', '.join(set_clauses)} "
                        "WHERE id = :post_id "
                        "RETURNING id, slug, title, excerpt, content_md, seo_title, "
                        "seo_description, author_name, is_published, published_at"
                    ),
                    params,
                )
                .mappings()
                .one()
            )
            return {
                **dict(updated),
                "id": str(updated["id"]),
                "published_at": updated["published_at"].isoformat(),
            }

    def delete_post(self, ctx: CompanyContext, post_id: UUID) -> None:
        with company_session(ctx) as conn:
            res = conn.execute(
                text("DELETE FROM blog_posts WHERE id = :post_id"),
                {"post_id": post_id},
            )
            if res.rowcount == 0:
                raise NotFoundError("Blog post not found")


@router.get("/api/public/blog")
def list_public_blog(
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.BLOG)),
) -> list[dict[str, Any]]:
    return SqlAlchemyBlogRepository().list_posts(ctx, published_only=True)


@router.get("/api/public/blog/{slug}")
def get_public_blog_post(
    slug: str,
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.BLOG)),
) -> dict[str, Any]:
    from app.organization.workspace.infrastructure.repository import SqlAlchemyWorkspaceRepository

    try:
        post = SqlAlchemyBlogRepository().get_published_post_by_slug(ctx, slug)
        ui_config = SqlAlchemyWorkspaceRepository().get_ui_config(ctx)
    except DomainError as exc:
        raise_http_from_domain(exc)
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


@router.get("/api/admin/blog")
def list_admin_blog(
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.BLOG)),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.DASHBOARD_VIEW)),
) -> list[dict[str, Any]]:
    return SqlAlchemyBlogRepository().list_posts(ctx, published_only=False)


@router.post("/api/admin/blog", status_code=201)
def create_blog_post(
    body: BlogPostCreateRequest,
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.BLOG)),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.BLOG_WRITE)),
) -> dict[str, Any]:
    try:
        return SqlAlchemyBlogRepository().create_post(ctx, body.model_dump())
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.patch("/api/admin/blog/{post_id}")
def update_blog_post(
    post_id: UUID,
    body: BlogPostUpdateRequest,
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.BLOG)),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.BLOG_WRITE)),
) -> dict[str, Any]:
    try:
        return SqlAlchemyBlogRepository().update_post(
            ctx, post_id, body.model_dump(exclude_unset=True)
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.delete("/api/admin/blog/{post_id}", status_code=204)
def delete_blog_post(
    post_id: UUID,
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.BLOG)),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.BLOG_WRITE)),
) -> Response:
    try:
        SqlAlchemyBlogRepository().delete_post(ctx, post_id)
    except DomainError as exc:
        raise_http_from_domain(exc)
    return Response(status_code=204)
