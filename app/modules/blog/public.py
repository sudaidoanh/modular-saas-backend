from __future__ import annotations

from typing import Any

from sqlalchemy import Connection

from app.modules.blog.infrastructure.repository import SqlAlchemyBlogRepository
from app.shared_kernel.domain.rules import apply_localized_blog_post
from app.shared_kernel.domain.value_objects import CompanyContext


def list_published_blog_posts_brief(
    ctx: CompanyContext,
    *,
    limit: int = 3,
    locale: str | None = None,
    conn: Connection | None = None,
) -> list[dict[str, Any]]:
    posts, _total = SqlAlchemyBlogRepository().list_posts_paginated(
        ctx,
        published_only=True,
        page=1,
        page_size=max(1, min(50, int(limit))),
        conn=conn,
    )
    if locale:
        return [apply_localized_blog_post(p, locale) for p in posts]
    return posts


def list_published_blog_posts_for_portal(
    ctx: CompanyContext,
    *,
    limit: int | None = None,
    conn: Connection | None = None,
) -> tuple[list[dict[str, Any]], int]:
    repo = SqlAlchemyBlogRepository()
    if limit is not None:
        return repo.list_posts_paginated(
            ctx,
            published_only=True,
            page=1,
            page_size=max(1, min(24, int(limit))),
            conn=conn,
        )
    posts = repo.list_posts(ctx, published_only=True, conn=conn)
    return posts, len(posts)


def list_public_sitemap_posts(
    ctx: CompanyContext,
    *,
    conn: Connection | None = None,
) -> list[dict[str, Any]]:
    return SqlAlchemyBlogRepository().list_public_sitemap_posts(ctx, conn=conn)


def count_blog_posts(
    ctx: CompanyContext,
    *,
    conn: Connection | None = None,
) -> int:
    return SqlAlchemyBlogRepository().count_posts(ctx, conn=conn)
