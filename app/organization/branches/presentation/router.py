from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends

from app.organization.branches.application.service import BranchApplicationService
from app.organization.branches.presentation.schemas import (
    BranchCreateRequest,
    BranchUpdateRequest,
)
from app.organization.branches.presentation.validators import (
    require_company_wide_branch_creation,
)
from app.shared_kernel.domain.constants import Permission
from app.shared_kernel.domain.exceptions import DomainError
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext
from app.shared_kernel.presentation.dependencies import (
    enforce_branch_scope,
    get_company_context,
    require_company_permission,
)
from app.shared_kernel.presentation.exception_handlers import raise_http_from_domain

router = APIRouter(prefix="/api/admin/branches", tags=["branches"])


@router.get("")
def list_branches(
    ctx: CompanyContext = Depends(get_company_context),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.DASHBOARD_VIEW)),
) -> list[dict[str, Any]]:
    return BranchApplicationService().list_branches(ctx)


@router.post("", status_code=201)
def create_branch(
    body: BranchCreateRequest,
    ctx: CompanyContext = Depends(get_company_context),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.BRANCHES_MANAGE)),
) -> dict[str, Any]:
    require_company_wide_branch_creation(principal, ctx.slug)
    try:
        return BranchApplicationService().create_branch(ctx, body.model_dump())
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
