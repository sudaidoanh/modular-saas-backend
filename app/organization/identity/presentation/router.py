from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Response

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
from app.shared_kernel.domain.constants import Permission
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
def login(body: LoginRequest) -> dict[str, Any]:
    try:
        return IdentityApplicationService().login(body.email, body.password)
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
    ctx: CompanyContext = Depends(get_company_context),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.TEAM_MANAGE)),
) -> list[dict[str, Any]]:
    try:
        return IdentityApplicationService().list_team(ctx)
    except DomainError as exc:
        raise_http_from_domain(exc)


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
        return execute_idempotent(
            idempotency_key,
            "POST",
            "/api/admin/team",
            payload,
            response,
            lambda: _do_invite_member(ctx, principal, body),
            ctx=ctx,
            success_status=201,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


def _do_invite_member(
    ctx: CompanyContext,
    principal: AuthPrincipal,
    body: TeamInviteRequest,
) -> dict[str, Any]:
    validate_team_invite_input(body.email, body.full_name, body.role, body.branch_id)
    return IdentityApplicationService().invite_member(
        ctx,
        principal,
        email=body.email,
        full_name=body.full_name,
        password=body.password,
        role=body.role,
        branch_id=body.branch_id,
    )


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
