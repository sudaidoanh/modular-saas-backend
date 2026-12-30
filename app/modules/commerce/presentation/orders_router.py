from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Response

from app.modules.commerce.application.service import CommerceApplicationService
from app.modules.commerce.presentation.schemas import (
    OrderCreateRequest,
    OrderRefundRequest,
    OrderStatusUpdateRequest,
)
from app.modules.commerce.presentation.validators import (
    validate_order_items,
    validate_order_status,
    validate_refund_input,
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


@router.post("/api/storefront/orders", status_code=201)
def create_storefront_order(
    body: OrderCreateRequest,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.COMMERCE)),
) -> dict[str, Any]:
    items = [item.model_dump() for item in body.items]
    payload = body.model_dump()
    try:
        validate_order_items(items)
        return execute_idempotent(
            idempotency_key,
            "POST",
            "/api/storefront/orders",
            payload,
            response,
            lambda: CommerceApplicationService().create_order(
                ctx,
                branch_id=body.branch_id,
                customer_name=body.customer_name,
                customer_email=body.customer_email,
                items=items,
            ),
            ctx=ctx,
            success_status=201,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.get("/api/admin/orders")
def list_orders(
    response: Response,
    branch_id: str | None = None,
    q: str | None = None,
    status: str | None = None,
    page: int = Query(default=1, ge=1, le=MAX_PAGE),
    page_size: int = Query(default=50, ge=1, le=MAX_PAGE_SIZE),
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.COMMERCE)),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.ORDERS_READ)),
) -> list[dict[str, Any]]:
    effective_branch = enforce_branch_scope(principal, ctx.slug, branch_id)
    try:
        items, total_count = CommerceApplicationService().list_orders_paginated(
            ctx,
            branch_id=effective_branch,
            q=q,
            status=status,
            page=page,
            page_size=page_size,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)
    response.headers["X-Total-Count"] = str(total_count)
    return items


@router.get("/api/admin/orders/{order_id}")
def get_order_detail(
    order_id: UUID,
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.COMMERCE)),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.ORDERS_READ)),
) -> dict[str, Any]:
    service = CommerceApplicationService()
    try:
        existing_branch_id = service.get_order_branch_id(ctx, order_id)
    except DomainError as exc:
        raise_http_from_domain(exc)
    enforce_branch_scope(principal, ctx.slug, existing_branch_id)
    try:
        return service.get_order_detail(ctx, order_id)
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.patch("/api/admin/orders/{order_id}/status")
def update_order_status(
    order_id: UUID,
    body: OrderStatusUpdateRequest,
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.COMMERCE)),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.ORDERS_MANAGE)),
) -> dict[str, Any]:
    service = CommerceApplicationService()
    try:
        existing_branch_id = service.get_order_branch_id(ctx, order_id)
    except DomainError as exc:
        raise_http_from_domain(exc)
    enforce_branch_scope(principal, ctx.slug, existing_branch_id)
    try:
        validate_order_status(body.status)
        return service.update_order_status(
            ctx,
            order_id,
            body.status,
            body.notes,
            expected_version=body.version_lock,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.post("/api/admin/orders/{order_id}/refund", status_code=201)
def refund_order(
    order_id: UUID,
    body: OrderRefundRequest,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.COMMERCE)),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.ORDERS_MANAGE)),
) -> dict[str, Any]:
    service = CommerceApplicationService()
    try:
        order_branch_id = service.get_order_branch_id(ctx, order_id)
    except DomainError as exc:
        raise_http_from_domain(exc)
    enforce_branch_scope(principal, ctx.slug, order_branch_id)
    payload = body.model_dump()
    try:
        clean_reason = validate_refund_input(body.amount_cents, body.reason)
        return execute_idempotent(
            idempotency_key,
            "POST",
            f"/api/admin/orders/{order_id}/refund",
            payload,
            response,
            lambda: service.refund_order(
                ctx=ctx,
                order_id=order_id,
                amount_cents=body.amount_cents,
                reason=clean_reason,
                restock_items=body.restock_items,
                principal=principal,
            ),
            ctx=ctx,
            success_status=201,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.get("/api/admin/orders/{order_id}/refunds")
def list_order_refunds(
    order_id: UUID,
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.COMMERCE)),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.ORDERS_READ)),
) -> list[dict[str, Any]]:
    service = CommerceApplicationService()
    try:
        order_branch_id = service.get_order_branch_id(ctx, order_id)
    except DomainError as exc:
        raise_http_from_domain(exc)
    enforce_branch_scope(principal, ctx.slug, order_branch_id)
    try:
        return service.list_order_refunds(ctx, order_id)
    except DomainError as exc:
        raise_http_from_domain(exc)
