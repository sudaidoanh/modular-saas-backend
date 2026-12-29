from __future__ import annotations

from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.shared_kernel.domain.constants import ModuleKey, Permission
from app.shared_kernel.domain.exceptions import ConflictError, DomainError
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


@router.get("/api/public/blog")
def list_public_blog(
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.BLOG)),
) -> list[dict[str, Any]]:
    return SqlAlchemyBlogRepository().list_posts(ctx, published_only=True)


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
