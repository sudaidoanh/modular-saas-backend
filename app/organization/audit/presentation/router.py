from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Response

from app.organization.audit.infrastructure.repository import (
    SqlAlchemyAuditRepository,
    SqlAlchemyOutboxRepository,
)
from app.shared_kernel.domain.constants import Permission
from app.shared_kernel.domain.exceptions import DomainError
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext
from app.shared_kernel.infrastructure.mail.smtp_mail import SmtpMailAdapter
from app.shared_kernel.presentation.dependencies import (
    enforce_branch_scope,
    get_company_context,
    get_mail_adapter,
    require_company_permission,
)
from app.shared_kernel.presentation.exception_handlers import raise_http_from_domain

router = APIRouter(prefix="/api/admin/audit", tags=["audit"])


@router.get("/logs")
def list_audit_logs(
    response: Response,
    q: str | None = None,
    action: str | None = None,
    branch_id: str | None = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
    ctx: CompanyContext = Depends(get_company_context),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.ISOLATION_INSPECT)),
) -> list[dict[str, Any]]:
    effective_branch = enforce_branch_scope(principal, ctx.slug, branch_id)
    try:
        items, total = SqlAlchemyAuditRepository().list_logs_paginated(
            ctx,
            branch_id=effective_branch,
            q=q,
            action=action,
            page=page,
            page_size=page_size,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)
    response.headers["X-Total-Count"] = str(total)
    return items


@router.get("/outbox")
def list_outbox_events(
    response: Response,
    status: str | None = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
    ctx: CompanyContext = Depends(get_company_context),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.ISOLATION_INSPECT)),
) -> list[dict[str, Any]]:
    if principal.branch_scope_for(ctx.slug) is not None:
        raise HTTPException(
            status_code=403,
            detail="Forbidden: company-wide scope required for outbox inspection and relay",
        )
    try:
        items, total = SqlAlchemyOutboxRepository().list_events_paginated(
            ctx,
            status=status,
            page=page,
            page_size=page_size,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)
    response.headers["X-Total-Count"] = str(total)
    return items


@router.post("/outbox/relay")
def relay_outbox_events(
    ctx: CompanyContext = Depends(get_company_context),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.ISOLATION_INSPECT)),
    mail: SmtpMailAdapter = Depends(get_mail_adapter),
) -> dict[str, int]:
    if principal.branch_scope_for(ctx.slug) is not None:
        raise HTTPException(
            status_code=403,
            detail="Forbidden: company-wide scope required for outbox inspection and relay",
        )
    try:
        return SqlAlchemyOutboxRepository().relay_pending_events(ctx, mail)
    except DomainError as exc:
        raise_http_from_domain(exc)
