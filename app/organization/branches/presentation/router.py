from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Response

from app.organization.branches.application.service import BranchApplicationService
from app.organization.branches.presentation.schemas import (
    BranchCreateRequest,
    BranchUpdateRequest,
)
from app.organization.branches.presentation.validators import (
    require_company_wide_branch_creation,
)
from app.shared_kernel.domain.constants import MAX_PAGE, MAX_PAGE_SIZE, Permission
from app.shared_kernel.domain.exceptions import DomainError
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext
from app.shared_kernel.presentation.dependencies import (
    enforce_branch_scope,
    get_company_context,
    require_company_permission,
)
from app.shared_kernel.presentation.exception_handlers import raise_http_from_domain
from app.shared_kernel.presentation.idempotency import execute_idempotent

router = APIRouter(prefix="/api/admin/branches", tags=["branches"])


@router.get("")
def list_branches(
    response: Response,
    q: str | None = None,
    status: str | None = None,
    page: int = Query(default=1, ge=1, le=MAX_PAGE),
    page_size: int = Query(default=50, ge=1, le=MAX_PAGE_SIZE),
    ctx: CompanyContext = Depends(get_company_context),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.DASHBOARD_VIEW)),
) -> list[dict[str, Any]]:
    items, total_count = BranchApplicationService().list_branches_paginated(
        ctx,
        q=q,
        status=status,
        page=page,
        page_size=page_size,
    )
    response.headers["X-Total-Count"] = str(total_count)
    return items


@router.get("/{branch_id}")
def get_branch(
    branch_id: UUID,
    ctx: CompanyContext = Depends(get_company_context),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.BRANCHES_MANAGE)),
) -> dict[str, Any]:
    enforce_branch_scope(principal, ctx.slug, str(branch_id))
    try:
        return BranchApplicationService().get_branch(ctx, branch_id)
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.post("", status_code=201)
def create_branch(
    body: BranchCreateRequest,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ctx: CompanyContext = Depends(get_company_context),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.BRANCHES_MANAGE)),
) -> dict[str, Any]:
    require_company_wide_branch_creation(principal, ctx.slug)
    payload = body.model_dump()
    try:
        return execute_idempotent(
            idempotency_key,
            "POST",
            "/api/admin/branches",
            payload,
            response,
            lambda: BranchApplicationService().create_branch(ctx, payload),
            ctx=ctx,
            success_status=201,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.patch("/{branch_id}")
def update_branch(
    branch_id: UUID,
    body: BranchUpdateRequest,
    ctx: CompanyContext = Depends(get_company_context),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.BRANCHES_MANAGE)),
) -> dict[str, Any]:
    enforce_branch_scope(principal, ctx.slug, str(branch_id))
    try:
        return BranchApplicationService().update_branch(
            ctx, branch_id, body.model_dump(exclude_unset=True)
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.delete("/{branch_id}")
def archive_branch(
    branch_id: UUID,
    ctx: CompanyContext = Depends(get_company_context),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.BRANCHES_MANAGE)),
) -> dict[str, Any]:
    enforce_branch_scope(principal, ctx.slug, str(branch_id))
    try:
        return BranchApplicationService().archive_branch(ctx, branch_id)
    except DomainError as exc:
        raise_http_from_domain(exc)
