from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Header, Request

from app.platform.application.service import PlatformApplicationService
from app.platform.presentation.schemas import UnifiedPaymentSimulateRequest
from app.shared_kernel.domain.exceptions import DomainError
from app.shared_kernel.domain.value_objects import CompanyContext
from app.shared_kernel.infrastructure.mail.smtp_mail import SmtpMailAdapter
from app.shared_kernel.infrastructure.payment.sandbox_gateway import SandboxPaymentGateway
from app.shared_kernel.presentation.dependencies import (
    get_company_context,
    get_mail_adapter,
    get_payment_gateway,
)
from app.shared_kernel.presentation.exception_handlers import raise_http_from_domain

router = APIRouter()


@router.post("/api/payments/webhook")
async def unified_payment_webhook(
    request: Request,
    x_sandbox_signature: str = Header(..., alias="X-Sandbox-Signature"),
    ctx: CompanyContext = Depends(get_company_context),
    gateway: SandboxPaymentGateway = Depends(get_payment_gateway),
    mail: SmtpMailAdapter = Depends(get_mail_adapter),
) -> dict[str, Any]:
    raw_body = await request.body()
    try:
        return PlatformApplicationService().handle_payment_webhook(
            ctx, raw_body, x_sandbox_signature, gateway, mail
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.post("/api/payments/sandbox/simulate")
def simulate_unified_payment(
    body: UnifiedPaymentSimulateRequest,
    ctx: CompanyContext = Depends(get_company_context),
    gateway: SandboxPaymentGateway = Depends(get_payment_gateway),
    mail: SmtpMailAdapter = Depends(get_mail_adapter),
) -> dict[str, Any]:
    try:
        return PlatformApplicationService().simulate_payment(ctx, body.model_dump(), gateway, mail)
    except DomainError as exc:
        raise_http_from_domain(exc)
