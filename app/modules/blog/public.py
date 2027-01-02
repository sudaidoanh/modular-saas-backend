from __future__ import annotations

from typing import Any

from app.modules.blog.domain.ports import BlogRepositoryPort
from app.shared_kernel.domain.ports import TransactionHandle
from app.shared_kernel.domain.rules import apply_localized_blog_post
from app.shared_kernel.domain.value_objects import CompanyContext


def _blog_repo() -> BlogRepositoryPort:
    from app.modules.blog.wiring import get_blog_repository_port

    return get_blog_repository_port()


def list_published_blog_posts_brief(
    ctx: CompanyContext,
    *,
    limit: int = 3,
    locale: str | None = None,
    conn: TransactionHandle | None = None,
) -> list[dict[str, Any]]:
    posts, _total = _blog_repo().list_posts_paginated(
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
    conn: TransactionHandle | None = None,
) -> tuple[list[dict[str, Any]], int]:
    repo = _blog_repo()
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
    conn: TransactionHandle | None = None,
) -> list[dict[str, Any]]:
    return _blog_repo().list_public_sitemap_posts(ctx, conn=conn)


def count_blog_posts(
    ctx: CompanyContext,
    *,
    conn: TransactionHandle | None = None,
) -> int:
    return _blog_repo().count_posts(ctx, conn=conn)
