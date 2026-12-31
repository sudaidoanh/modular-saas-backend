from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Response

from app.organization.audit.application.service import AuditApplicationService
from app.organization.audit.presentation.validators import require_company_wide_outbox_scope
from app.shared_kernel.domain.constants import MAX_PAGE, MAX_PAGE_SIZE, Permission, Role
from app.shared_kernel.domain.exceptions import AuthorizationError, DomainError
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext
from app.shared_kernel.infrastructure.mail.smtp_mail import SmtpMailAdapter
from app.shared_kernel.presentation.dependencies import (
    enforce_branch_scope,
    get_company_context,
    get_mail_adapter,
    require_company_permission,
)
from app.shared_kernel.presentation.exception_handlers import raise_http_from_domain

router = APIRouter(tags=["audit"])


@router.get("/api/admin/audit/logs")
def list_audit_logs(
    response: Response,
    q: str | None = None,
    action: str | None = None,
    branch_id: str | None = None,
    request_id: str | None = Query(default=None),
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
            request_id=request_id,
            page=page,
            page_size=page_size,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)
    response.headers["X-Total-Count"] = str(total)
    return items


@router.get("/api/admin/audit/outbox")
def list_outbox_events(
    response: Response,
    status: str | None = None,
    request_id: str | None = Query(default=None),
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
            request_id=request_id,
            page=page,
            page_size=page_size,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)
    response.headers["X-Total-Count"] = str(total)
    return items


@router.get("/api/admin/audit/trace/{request_id}")
def get_audit_request_trace(
    request_id: str,
    ctx: CompanyContext = Depends(get_company_context),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.ISOLATION_INSPECT)),
) -> dict[str, Any]:
    require_company_wide_outbox_scope(principal, ctx.slug)
    try:
        return AuditApplicationService().get_request_trace(ctx, request_id)
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.post("/api/admin/audit/outbox/relay")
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


@router.get("/api/admin/audit/outbox/queue-status")
def get_outbox_queue_status(
    ctx: CompanyContext = Depends(get_company_context),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.ISOLATION_INSPECT)),
) -> dict[str, Any]:
    require_company_wide_outbox_scope(principal, ctx.slug)
    return AuditApplicationService().get_outbox_queue_status()


@router.post("/api/admin/audit/outbox/dispatch")
def dispatch_pending_outbox(
    ctx: CompanyContext = Depends(get_company_context),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.ISOLATION_INSPECT)),
) -> dict[str, Any]:
    require_company_wide_outbox_scope(principal, ctx.slug)
    try:
        return AuditApplicationService().dispatch_pending_outbox_events(ctx)
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.get("/api/admin/notifications")
def list_tenant_notifications(
    limit: int = Query(default=30, ge=1, le=50),
    ctx: CompanyContext = Depends(get_company_context),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.DASHBOARD_VIEW)),
) -> dict[str, Any]:
    role = principal.role_for_company(ctx.slug)
    return AuditApplicationService().list_tenant_notifications(
        ctx.slug,
        limit=limit,
        user_id=str(principal.user_id),
        role=role.value if role is not None else None,
    )


@router.post("/api/admin/notifications/read-all")
def mark_tenant_notifications_read(
    ctx: CompanyContext = Depends(get_company_context),
    principal: AuthPrincipal = Depends(require_company_permission(Permission.DASHBOARD_VIEW)),
) -> dict[str, int]:
    if principal.role_for_company(ctx.slug) == Role.MAINTENANCE_TECH:
        raise_http_from_domain(
            AuthorizationError("Temporary maintenance accounts are strictly read-only")
        )
    return AuditApplicationService().mark_tenant_notifications_read(ctx.slug)
