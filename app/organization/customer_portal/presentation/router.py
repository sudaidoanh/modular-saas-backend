from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from app.organization.customer_portal.application.service import CustomerPortalApplicationService
from app.organization.customer_portal.presentation.schemas import (
    CustomerOtpRequest,
    CustomerOtpVerifyRequest,
)
from app.organization.customer_portal.presentation.validators import (
    normalize_customer_email,
    require_customer_email,
)
from app.shared_kernel.domain.exceptions import DomainError
from app.shared_kernel.domain.value_objects import CompanyContext
from app.shared_kernel.infrastructure.mail.smtp_mail import SmtpMailAdapter
from app.shared_kernel.presentation.dependencies import (
    get_company_context,
    get_mail_adapter,
)
from app.shared_kernel.presentation.exception_handlers import raise_http_from_domain

router = APIRouter(prefix="/api/public/customer", tags=["customer-portal"])


@router.post("/request-code")
def request_customer_otp(
    body: CustomerOtpRequest,
    ctx: CompanyContext = Depends(get_company_context),
    mail: SmtpMailAdapter = Depends(get_mail_adapter),
) -> dict[str, Any]:
    try:
        email = normalize_customer_email(body.email)
        return CustomerPortalApplicationService().request_code(ctx, email, mail=mail)
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.post("/verify")
def verify_customer_otp(
    body: CustomerOtpVerifyRequest,
    ctx: CompanyContext = Depends(get_company_context),
) -> dict[str, Any]:
    try:
        email = normalize_customer_email(body.email)
        return CustomerPortalApplicationService().verify_code(ctx, email, body.code)
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.get("/orders")
def list_customer_orders(
    ctx: CompanyContext = Depends(get_company_context),
    customer_email: str = Depends(require_customer_email),
) -> list[dict[str, Any]]:
    try:
        return CustomerPortalApplicationService().list_orders(ctx, customer_email)
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.get("/lookups")
def list_customer_lookups(
    ctx: CompanyContext = Depends(get_company_context),
    customer_email: str = Depends(require_customer_email),
) -> list[dict[str, Any]]:
    try:
        return CustomerPortalApplicationService().list_lookups(ctx, customer_email)
    except DomainError as exc:
        raise_http_from_domain(exc)
