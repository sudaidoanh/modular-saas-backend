from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Response
from fastapi.responses import HTMLResponse

from app.platform.application.service import PlatformApplicationService
from app.platform.presentation.schemas import MonthlyCloseRequest
from app.shared_kernel.domain.constants import Permission
from app.shared_kernel.domain.exceptions import DomainError
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext
from app.shared_kernel.infrastructure.mail.smtp_mail import SmtpMailAdapter
from app.shared_kernel.infrastructure.payment.sandbox_gateway import SandboxPaymentGateway
from app.shared_kernel.presentation.dependencies import (
    get_company_context,
    get_mail_adapter,
    get_payment_gateway,
    require_company_permission,
)
from app.shared_kernel.presentation.exception_handlers import raise_http_from_domain
from app.shared_kernel.presentation.idempotency import execute_idempotent

router = APIRouter()


@router.get("/api/admin/billing")
def company_billing_overview(
    ctx: CompanyContext = Depends(get_company_context),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.COMPANY_BILLING)),
) -> dict[str, Any]:
    return PlatformApplicationService().get_company_billing_overview(ctx)


@router.post("/api/admin/billing/close-month")
def company_generate_monthly_invoice(
    body: MonthlyCloseRequest,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ctx: CompanyContext = Depends(get_company_context),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.COMPANY_BILLING)),
) -> dict[str, Any]:
    payload = body.model_dump()
    try:
        return execute_idempotent(
            idempotency_key,
            "POST",
            "/api/admin/billing/close-month",
            payload,
            response,
            lambda: PlatformApplicationService().generate_company_monthly_invoice(
                ctx, body.billing_month
            ),
            ctx=ctx,
            success_status=200,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.get("/api/admin/billing/invoices/{invoice_id}/printable", response_class=HTMLResponse)
def company_printable_commission_invoice(
    invoice_id: UUID,
    ctx: CompanyContext = Depends(get_company_context),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.COMPANY_BILLING)),
) -> HTMLResponse:
    try:
        content = PlatformApplicationService().render_company_printable_invoice(ctx, invoice_id)
        return HTMLResponse(
            content=content,
            headers={"Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'"},
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.post("/api/admin/billing/invoices/{invoice_id}/pay")
def company_owner_pay_commission_invoice(
    invoice_id: UUID,
    ctx: CompanyContext = Depends(get_company_context),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.COMPANY_BILLING)),
    gateway: SandboxPaymentGateway = Depends(get_payment_gateway),
    mail: SmtpMailAdapter = Depends(get_mail_adapter),
) -> dict[str, Any]:
    """Company Owner clicks Pay on the 1st-of-month 1% Commission Invoice."""
    try:
        return PlatformApplicationService().pay_commission_invoice(ctx, invoice_id, gateway, mail)
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.post("/api/admin/billing/modules/{module_code}/subscribe")
def company_subscribe_module(
    module_code: str,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ctx: CompanyContext = Depends(get_company_context),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.COMPANY_BILLING)),
) -> dict[str, Any]:
    """Idempotently subscribe to an add-on module and execute its DB-owner DDL migration."""
    try:
        return execute_idempotent(
            idempotency_key,
            "POST",
            f"/api/admin/billing/modules/{module_code}/subscribe",
            {"module_code": module_code},
            response,
            lambda: PlatformApplicationService().subscribe_company_module(ctx, module_code),
            ctx=ctx,
            success_status=200,
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.post("/api/admin/billing/modules/{module_code}/cancel")
def company_cancel_module(
    module_code: str,
    ctx: CompanyContext = Depends(get_company_context),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.COMPANY_BILLING)),
) -> dict[str, Any]:
    """Schedule a module for deletion with a 30-day soft-retention countdown."""
    try:
        return PlatformApplicationService().cancel_company_module(ctx, module_code)
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.post("/api/admin/billing/modules/{module_code}/restore")
def company_restore_module(
    module_code: str,
    ctx: CompanyContext = Depends(get_company_context),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.COMPANY_BILLING)),
) -> dict[str, Any]:
    """Cancel pending deletion and restore a module before its retention window expires."""
    try:
        return PlatformApplicationService().restore_company_module(ctx, module_code)
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.post("/api/admin/billing/plan/cancel")
def company_cancel_plan(
    ctx: CompanyContext = Depends(get_company_context),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.COMPANY_BILLING)),
) -> dict[str, Any]:
    """Schedule workspace plan cancellation with a 30-day soft-retention countdown."""
    try:
        return PlatformApplicationService().cancel_company_plan(ctx)
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.post("/api/admin/billing/plan/restore")
def company_restore_plan(
    ctx: CompanyContext = Depends(get_company_context),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.COMPANY_BILLING)),
) -> dict[str, Any]:
    """Restore a workspace plan that is pending deletion before retention expiry."""
    try:
        return PlatformApplicationService().restore_company_plan(ctx)
    except DomainError as exc:
        raise_http_from_domain(exc)
