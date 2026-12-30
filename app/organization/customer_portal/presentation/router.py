from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Response

from app.organization.customer_portal.application.service import CustomerPortalApplicationService
from app.organization.customer_portal.presentation.schemas import (
    CustomerOtpRequest,
    CustomerOtpVerifyRequest,
)
from app.organization.customer_portal.presentation.validators import (
    normalize_customer_email,
    require_customer_email,
)
from app.shared_kernel.domain.constants import MAX_PAGE, MAX_PAGE_SIZE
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
    response: Response,
    page: int = Query(default=1, ge=1, le=MAX_PAGE),
    page_size: int = Query(default=50, ge=1, le=MAX_PAGE_SIZE),
    ctx: CompanyContext = Depends(get_company_context),
    customer_email: str = Depends(require_customer_email),
) -> list[dict[str, Any]]:
    try:
        items, total_count = CustomerPortalApplicationService().list_orders_paginated(
            ctx, customer_email, page=page, page_size=page_size
        )
    except DomainError as exc:
        raise_http_from_domain(exc)
    response.headers["X-Total-Count"] = str(total_count)
    return items


@router.get("/lookups")
def list_customer_lookups(
    response: Response,
    page: int = Query(default=1, ge=1, le=MAX_PAGE),
    page_size: int = Query(default=50, ge=1, le=MAX_PAGE_SIZE),
    ctx: CompanyContext = Depends(get_company_context),
    customer_email: str = Depends(require_customer_email),
) -> list[dict[str, Any]]:
    try:
        items, total_count = CustomerPortalApplicationService().list_lookups_paginated(
            ctx, customer_email, page=page, page_size=page_size
        )
    except DomainError as exc:
        raise_http_from_domain(exc)
    response.headers["X-Total-Count"] = str(total_count)
    return items
