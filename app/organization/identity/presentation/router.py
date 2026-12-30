from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request, Response

from app.organization.identity.application.service import IdentityApplicationService
from app.organization.identity.presentation.schemas import (
    ChangePasswordRequest,
    LoginRequest,
    TeamInviteRequest,
    TeamUpdateRequest,
)
from app.organization.identity.presentation.validators import (
    validate_not_self_revoke,
    validate_team_invite_input,
    validate_team_update_input,
)
from app.shared_kernel.domain.constants import MAX_PAGE, MAX_PAGE_SIZE, Permission
from app.shared_kernel.domain.exceptions import DomainError
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext
from app.shared_kernel.presentation.dependencies import (
    get_company_context,
    get_current_principal,
    require_company_permission,
)
from app.shared_kernel.presentation.exception_handlers import raise_http_from_domain
from app.shared_kernel.presentation.idempotency import execute_idempotent

router = APIRouter(tags=["identity"])


@router.post("/api/auth/login")
def login(
    body: LoginRequest,
    request: Request,
    x_auth_realm: str | None = Header(default=None, alias="X-Auth-Realm"),
    x_company_slug: str | None = Header(default=None, alias="X-Company-Slug"),
) -> dict[str, Any]:
    client_ip = request.client.host if request.client and request.client.host else "unknown"
    try:
        return IdentityApplicationService().login(
            body.email,
            body.password,
            client_ip=client_ip,
            auth_realm=x_auth_realm,
            company_slug=x_company_slug,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.get("/api/auth/me")
def me(principal: AuthPrincipal = Depends(get_current_principal)) -> dict[str, Any]:
    return IdentityApplicationService().get_me(principal)


@router.post("/api/auth/change-password")
def change_password(
    body: ChangePasswordRequest,
    principal: AuthPrincipal = Depends(get_current_principal),
) -> dict[str, str]:
    try:
        return IdentityApplicationService().change_password(
            principal.user_id, body.current_password, body.new_password
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.get("/api/admin/team")
def list_team(
    response: Response,
    q: str | None = None,
    role: str | None = None,
    page: int = Query(default=1, ge=1, le=MAX_PAGE),
    page_size: int = Query(default=50, ge=1, le=MAX_PAGE_SIZE),
    ctx: CompanyContext = Depends(get_company_context),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.TEAM_MANAGE)),
) -> list[dict[str, Any]]:
    try:
        items, total_count = IdentityApplicationService().list_team_paginated(
            ctx,
            q=q,
            role=role,
            page=page,
            page_size=page_size,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)
    response.headers["X-Total-Count"] = str(total_count)
    return items


@router.get("/api/admin/team/{user_id}")
def get_team_member(
    user_id: UUID,
    ctx: CompanyContext = Depends(get_company_context),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.TEAM_MANAGE)),
) -> dict[str, Any]:
    try:
        return IdentityApplicationService().get_team_member(ctx, user_id)
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.post("/api/admin/team", status_code=201)
def invite_team_member(
    body: TeamInviteRequest,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ctx: CompanyContext = Depends(get_company_context),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.TEAM_MANAGE)),
) -> dict[str, Any]:
    payload = body.model_dump()
    try:
        validate_team_invite_input(body.email, body.full_name, body.role, body.branch_id)
        return execute_idempotent(
            idempotency_key,
            "POST",
            "/api/admin/team",
            payload,
            response,
            lambda: IdentityApplicationService().invite_member(
                ctx,
                principal,
                email=body.email,
                full_name=body.full_name,
                password=body.password,
                role=body.role,
                branch_id=body.branch_id,
            ),
            ctx=ctx,
            success_status=201,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.patch("/api/admin/team/{user_id}")
def update_team_member(
    user_id: UUID,
    body: TeamUpdateRequest,
    ctx: CompanyContext = Depends(get_company_context),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.TEAM_MANAGE)),
) -> dict[str, Any]:
    try:
        validate_team_update_input(
            principal.user_id,
            user_id,
            body.role,
            body.branch_id,
            body.clear_branch_scope,
        )
        return IdentityApplicationService().update_member(
            ctx,
            principal,
            user_id,
            role=body.role,
            branch_id=body.branch_id,
            clear_branch_scope=body.clear_branch_scope,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.delete("/api/admin/team/{user_id}", status_code=204)
def remove_team_member(
    user_id: UUID,
    ctx: CompanyContext = Depends(get_company_context),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.TEAM_MANAGE)),
) -> None:
    try:
        validate_not_self_revoke(principal.user_id, user_id)
        IdentityApplicationService().remove_member(ctx, principal, user_id)
    except DomainError as exc:
        raise_http_from_domain(exc)
