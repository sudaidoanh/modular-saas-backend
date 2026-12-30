from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends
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
    ctx: CompanyContext = Depends(get_company_context),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.COMPANY_BILLING)),
) -> dict[str, Any]:
    try:
        return PlatformApplicationService().generate_company_monthly_invoice(
            ctx, body.billing_month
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
