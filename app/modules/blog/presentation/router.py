from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Response

from app.modules.blog.application.service import BlogApplicationService
from app.modules.blog.presentation.schemas import (
    BlogPostCreateRequest,
    BlogPostUpdateRequest,
)
from app.modules.blog.presentation.validators import (
    validate_blog_create_payload,
    validate_blog_update_payload,
)
from app.shared_kernel.domain.constants import (
    DEFAULT_PAGE_SIZE,
    MAX_PAGE,
    MAX_PAGE_SIZE,
    ModuleKey,
    Permission,
)
from app.shared_kernel.domain.exceptions import DomainError
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext
from app.shared_kernel.presentation.dependencies import (
    require_company_permission,
    require_module_enabled,
)
from app.shared_kernel.presentation.exception_handlers import raise_http_from_domain
from app.shared_kernel.presentation.idempotency import execute_idempotent

router = APIRouter(tags=["blog"])


@router.get("/api/public/blog")
def list_public_blog(
    response: Response,
    q: str | None = None,
    lang: str | None = None,
    accept_language: str | None = Header(default=None, alias="Accept-Language"),
    page: int = Query(default=1, ge=1, le=MAX_PAGE),
    page_size: int = Query(default=DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.BLOG)),
) -> list[dict[str, Any]]:
    items, total_count = BlogApplicationService().list_posts_paginated(
        ctx,
        published_only=True,
        q=q,
        page=page,
        page_size=page_size,
        lang=lang,
        accept_language=accept_language,
        localize=True,
    )
    response.headers["X-Total-Count"] = str(total_count)
    return items


@router.get("/api/public/blog/{slug}")
def get_public_blog_post(
    slug: str,
    lang: str | None = None,
    accept_language: str | None = Header(default=None, alias="Accept-Language"),
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.BLOG)),
) -> dict[str, Any]:
    try:
        return BlogApplicationService().get_public_blog_post_detail(
            ctx,
            slug,
            lang=lang,
            accept_language=accept_language,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.get("/api/admin/blog")
def list_admin_blog(
    response: Response,
    q: str | None = None,
    is_published: bool | None = None,
    page: int = Query(default=1, ge=1, le=MAX_PAGE),
    page_size: int = Query(default=50, ge=1, le=MAX_PAGE_SIZE),
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.BLOG)),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.DASHBOARD_VIEW)),
) -> list[dict[str, Any]]:
    items, total_count = BlogApplicationService().list_posts_paginated(
        ctx,
        published_only=False,
        is_published=is_published,
        q=q,
        page=page,
        page_size=page_size,
    )
    response.headers["X-Total-Count"] = str(total_count)
    return items


@router.get("/api/admin/blog/{post_id}")
def get_admin_blog_post(
    post_id: UUID,
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.BLOG)),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.BLOG_WRITE)),
) -> dict[str, Any]:
    try:
        return BlogApplicationService().get_post(ctx, post_id)
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.post("/api/admin/blog", status_code=201)
def create_blog_post(
    body: BlogPostCreateRequest,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.BLOG)),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.BLOG_WRITE)),
) -> dict[str, Any]:
    payload = body.model_dump()
    try:
        payload = validate_blog_create_payload(payload)
        return execute_idempotent(
            idempotency_key,
            "POST",
            "/api/admin/blog",
            payload,
            response,
            lambda: BlogApplicationService().create_post(ctx, payload),
            ctx=ctx,
            success_status=201,
        )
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
        payload = validate_blog_update_payload(body.model_dump(exclude_unset=True))
        return BlogApplicationService().update_post(ctx, post_id, payload)
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.delete("/api/admin/blog/{post_id}", status_code=204)
def delete_blog_post(
    post_id: UUID,
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.BLOG)),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.BLOG_WRITE)),
) -> Response:
    try:
        BlogApplicationService().delete_post(ctx, post_id)
    except DomainError as exc:
        raise_http_from_domain(exc)
    return Response(status_code=204)
