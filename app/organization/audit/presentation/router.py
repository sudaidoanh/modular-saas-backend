from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Response

from app.organization.audit.application.service import AuditApplicationService
from app.organization.audit.presentation.validators import require_company_wide_outbox_scope
from app.shared_kernel.domain.constants import MAX_PAGE, MAX_PAGE_SIZE, Permission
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
    page: int = Query(default=1, ge=1, le=MAX_PAGE),
    page_size: int = Query(default=50, ge=1, le=MAX_PAGE_SIZE),
    ctx: CompanyContext = Depends(get_company_context),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.ISOLATION_INSPECT)),
) -> list[dict[str, Any]]:
    effective_branch = enforce_branch_scope(principal, ctx.slug, branch_id)
    try:
        items, total = AuditApplicationService().list_logs_paginated(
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
    page: int = Query(default=1, ge=1, le=MAX_PAGE),
    page_size: int = Query(default=50, ge=1, le=MAX_PAGE_SIZE),
    ctx: CompanyContext = Depends(get_company_context),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.ISOLATION_INSPECT)),
) -> list[dict[str, Any]]:
    require_company_wide_outbox_scope(principal, ctx.slug)
    try:
        items, total = AuditApplicationService().list_outbox_events_paginated(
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
    require_company_wide_outbox_scope(principal, ctx.slug)
    try:
        return AuditApplicationService().relay_outbox_events(ctx, mail)
    except DomainError as exc:
        raise_http_from_domain(exc)
