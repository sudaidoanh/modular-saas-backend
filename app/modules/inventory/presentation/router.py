from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Header, Query, Response

from app.modules.inventory.application.service import InventoryApplicationService
from app.modules.inventory.presentation.schemas import (
    InventoryUpsertRequest,
    StockTransferRequest,
)
from app.modules.inventory.presentation.validators import (
    validate_stock_transfer_input,
    validate_stock_upsert_input,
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

router = APIRouter(prefix="/api/admin/inventory", tags=["inventory"])


@router.get("")
def list_inventory(
    response: Response,
    branch_id: str | None = None,
    product_id: str | None = None,
    q: str | None = None,
    page: int = Query(default=1, ge=1, le=MAX_PAGE),
    page_size: int = Query(default=50, ge=1, le=MAX_PAGE_SIZE),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.CATALOG_READ)),
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.INVENTORY)),
) -> list[dict[str, Any]]:
    effective_branch = enforce_branch_scope(principal, ctx.slug, branch_id)
    try:
        items, total_count = InventoryApplicationService().list_inventory_paginated(
            ctx,
            branch_id=effective_branch,
            product_id=product_id,
            q=q,
            page=page,
            page_size=page_size,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)
    response.headers["X-Total-Count"] = str(total_count)
    return items


@router.put("")
def upsert_inventory(
    body: InventoryUpsertRequest,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.CATALOG_WRITE)),
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.INVENTORY)),
) -> dict[str, Any]:
    enforce_branch_scope(principal, ctx.slug, body.branch_id)
    payload = body.model_dump()
    try:
        validate_stock_upsert_input(body.branch_id, body.product_id, body.stock_qty)
        return execute_idempotent(
            idempotency_key,
            "PUT",
            "/api/admin/inventory",
            payload,
            response,
            lambda: InventoryApplicationService().upsert_stock(
                ctx,
                branch_id=body.branch_id,
                product_id=body.product_id,
                stock_qty=body.stock_qty,
            ),
            ctx=ctx,
            success_status=200,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.get("/transfers")
def list_transfers(
    response: Response,
    branch_id: str | None = None,
    page: int = Query(default=1, ge=1, le=MAX_PAGE),
    page_size: int = Query(default=50, ge=1, le=MAX_PAGE_SIZE),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.CATALOG_READ)),
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.INVENTORY)),
) -> list[dict[str, Any]]:
    effective_branch = enforce_branch_scope(principal, ctx.slug, branch_id)
    try:
        items, total_count = InventoryApplicationService().list_transfers_paginated(
            ctx,
            branch_id=effective_branch,
            page=page,
            page_size=page_size,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)
    response.headers["X-Total-Count"] = str(total_count)
    return items


@router.post("/transfers", status_code=201)
def create_transfer(
    body: StockTransferRequest,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.CATALOG_WRITE)),
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.INVENTORY)),
) -> dict[str, Any]:
    enforce_branch_scope(principal, ctx.slug, body.from_branch_id)
    payload = body.model_dump()
    try:
        validate_stock_transfer_input(
            body.product_id,
            body.from_branch_id,
            body.to_branch_id,
            body.quantity,
        )
        return execute_idempotent(
            idempotency_key,
            "POST",
            "/api/admin/inventory/transfers",
            payload,
            response,
            lambda: InventoryApplicationService().transfer_stock(
                ctx,
                product_id=body.product_id,
                from_branch_id=body.from_branch_id,
                to_branch_id=body.to_branch_id,
                quantity=body.quantity,
                notes=body.notes,
                principal=principal,
            ),
            ctx=ctx,
            success_status=201,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)
