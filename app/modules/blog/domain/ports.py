from __future__ import annotations

from typing import Any, Protocol
from uuid import UUID

from app.shared_kernel.domain.ports import TransactionHandle
from app.shared_kernel.domain.value_objects import CompanyContext


class BlogRepositoryPort(Protocol):
    def list_posts(
        self,
        ctx: CompanyContext,
        published_only: bool = True,
        *,
        conn: TransactionHandle | None = None,
    ) -> list[dict[str, Any]]: ...

    def list_posts_paginated(
        self,
        ctx: CompanyContext,
        *,
        published_only: bool = False,
        is_published: bool | None = None,
        q: str | None = None,
        page: int = 1,
        page_size: int = 50,
        conn: TransactionHandle | None = None,
    ) -> tuple[list[dict[str, Any]], int]: ...

    def get_post(self, ctx: CompanyContext, post_id: UUID) -> dict[str, Any]: ...

    def get_published_post_by_slug(self, ctx: CompanyContext, slug: str) -> dict[str, Any]: ...

    def create_post(self, ctx: CompanyContext, data: dict[str, Any]) -> dict[str, Any]: ...

    def update_post(
        self, ctx: CompanyContext, post_id: UUID, data: dict[str, Any]
    ) -> dict[str, Any]: ...

    def delete_post(self, ctx: CompanyContext, post_id: UUID) -> None: ...

    def list_public_sitemap_posts(
        self,
        ctx: CompanyContext,
        *,
        conn: TransactionHandle | None = None,
    ) -> list[dict[str, Any]]: ...

    def count_posts(
        self,
        ctx: CompanyContext,
        *,
        conn: TransactionHandle | None = None,
    ) -> int: ...
