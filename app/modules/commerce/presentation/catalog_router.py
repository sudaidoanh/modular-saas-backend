from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Response

from app.modules.commerce.application.service import CommerceApplicationService
from app.modules.commerce.presentation.schemas import (
    CategoryCreateRequest,
    CategoryUpdateRequest,
    ProductCreateRequest,
    ProductUpdateRequest,
)
from app.modules.commerce.presentation.validators import (
    assert_product_branch_mutable,
    validate_product_image_url,
)
from app.shared_kernel.domain.constants import MAX_PAGE, MAX_PAGE_SIZE, ModuleKey, Permission
from app.shared_kernel.domain.exceptions import DomainError
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext
from app.shared_kernel.presentation.dependencies import (
    enforce_branch_scope,
    require_company_permission,
    require_module_enabled,
)
from app.shared_kernel.presentation.exception_handlers import raise_http_from_domain
from app.shared_kernel.presentation.idempotency import execute_idempotent

router = APIRouter()


@router.get("/api/admin/categories")
def list_categories(
    response: Response,
    q: str | None = None,
    is_visible: bool | None = None,
    page: int = Query(default=1, ge=1, le=MAX_PAGE),
    page_size: int = Query(default=50, ge=1, le=MAX_PAGE_SIZE),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.CATALOG_READ)),
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.COMMERCE)),
) -> list[dict[str, Any]]:
    try:
        items, total_count = CommerceApplicationService().list_categories_paginated(
            ctx,
            q=q,
            is_visible=is_visible,
            page=page,
            page_size=page_size,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)
    response.headers["X-Total-Count"] = str(total_count)
    return items


@router.get("/api/admin/categories/{category_id}")
def get_category(
    category_id: UUID,
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.CATALOG_READ)),
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.COMMERCE)),
) -> dict[str, Any]:
    try:
        return CommerceApplicationService().get_category(ctx, category_id)
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.post("/api/admin/categories", status_code=201)
def create_category(
    body: CategoryCreateRequest,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.CATALOG_WRITE)),
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.COMMERCE)),
) -> dict[str, Any]:
    payload = body.model_dump()
    try:
        return execute_idempotent(
            idempotency_key,
            "POST",
            "/api/admin/categories",
            payload,
            response,
            lambda: CommerceApplicationService().create_category(ctx, payload),
            ctx=ctx,
            success_status=201,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.patch("/api/admin/categories/{category_id}")
def update_category(
    category_id: UUID,
    body: CategoryUpdateRequest,
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.CATALOG_WRITE)),
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.COMMERCE)),
) -> dict[str, Any]:
    try:
        return CommerceApplicationService().update_category(
            ctx, category_id, body.model_dump(exclude_unset=True)
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.delete("/api/admin/categories/{category_id}", status_code=204)
def delete_category(
    category_id: UUID,
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.CATALOG_WRITE)),
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.COMMERCE)),
) -> Response:
    try:
        CommerceApplicationService().delete_category(ctx, category_id)
    except DomainError as exc:
        raise_http_from_domain(exc)
    return Response(status_code=204)


@router.get("/api/admin/products")
def list_products(
    response: Response,
    category_id: str | None = None,
    branch_id: str | None = None,
    q: str | None = None,
    page: int = Query(default=1, ge=1, le=MAX_PAGE),
    page_size: int = Query(default=50, ge=1, le=MAX_PAGE_SIZE),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.CATALOG_READ)),
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.COMMERCE)),
) -> list[dict[str, Any]]:
    effective_branch = enforce_branch_scope(principal, ctx.slug, branch_id)
    try:
        items, total_count = CommerceApplicationService().list_products_paginated(
            ctx,
            category_id=category_id,
            branch_id=effective_branch,
            q=q,
            page=page,
            page_size=page_size,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)
    response.headers["X-Total-Count"] = str(total_count)
    return items


@router.get("/api/admin/products/{product_id}")
def get_product(
    product_id: UUID,
    principal: AuthPrincipal = Depends(require_company_permission(Permission.CATALOG_READ)),
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.COMMERCE)),
) -> dict[str, Any]:
    try:
        product = CommerceApplicationService().get_product(ctx, product_id)
    except DomainError as exc:
        raise_http_from_domain(exc)
    enforce_branch_scope(principal, ctx.slug, product["branch_id"])
    return product


@router.post("/api/admin/products", status_code=201)
def create_product(
    body: ProductCreateRequest,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.CATALOG_WRITE)),
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.COMMERCE)),
) -> dict[str, Any]:
    data = body.model_dump()
    data["branch_id"] = enforce_branch_scope(principal, ctx.slug, body.branch_id)
    try:
        data["image_url"] = validate_product_image_url(body.image_url)
        return execute_idempotent(
            idempotency_key,
            "POST",
            "/api/admin/products",
            data,
            response,
            lambda: CommerceApplicationService().create_product(ctx, data),
            ctx=ctx,
            success_status=201,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.patch("/api/admin/products/{product_id}")
def update_product(
    product_id: UUID,
    body: ProductUpdateRequest,
    principal: AuthPrincipal = Depends(require_company_permission(Permission.CATALOG_WRITE)),
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.COMMERCE)),
) -> dict[str, Any]:
    service = CommerceApplicationService()
    try:
        existing_branch_id = service.get_product_branch_id(ctx, product_id)
    except DomainError as exc:
        raise_http_from_domain(exc)
    assert_product_branch_mutable(principal, ctx.slug, existing_branch_id)
    data = body.model_dump(exclude_unset=True)
    if "branch_id" in data:
        assert_product_branch_mutable(principal, ctx.slug, data["branch_id"])
    try:
        if "image_url" in data:
            data["image_url"] = validate_product_image_url(data["image_url"])
        return service.update_product(ctx, product_id, data)
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.delete("/api/admin/products/{product_id}", status_code=204)
def delete_product(
    product_id: UUID,
    principal: AuthPrincipal = Depends(require_company_permission(Permission.CATALOG_WRITE)),
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.COMMERCE)),
) -> Response:
    service = CommerceApplicationService()
    try:
        existing_branch_id = service.get_product_branch_id(ctx, product_id)
    except DomainError as exc:
        raise_http_from_domain(exc)
    assert_product_branch_mutable(principal, ctx.slug, existing_branch_id)
    try:
        service.delete_product(ctx, product_id)
    except DomainError as exc:
        raise_http_from_domain(exc)
    return Response(status_code=204)
