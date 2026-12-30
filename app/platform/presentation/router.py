from __future__ import annotations

import json
from datetime import date
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from app.platform.billing.application.monthly_close_cli import close_month_for_all_companies
from app.platform.billing.infrastructure.repository import SqlAlchemyBillingRepository
from app.platform.companies.infrastructure.repository import SqlAlchemyCompanyRepository
from app.platform.payments.application.use_cases import UnifiedPaymentWebhookUseCase
from app.platform.plans.infrastructure.repository import SqlAlchemyPlanRepository
from app.shared_kernel.domain.constants import Permission, PlanCode
from app.shared_kernel.domain.exceptions import DomainError, NotFoundError
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext
from app.shared_kernel.infrastructure.cloud.factory import CloudServices
from app.shared_kernel.infrastructure.config import get_settings
from app.shared_kernel.infrastructure.db.migrations import get_migration_status, run_all_migrations
from app.shared_kernel.infrastructure.mail.smtp_mail import SmtpMailAdapter
from app.shared_kernel.infrastructure.payment.sandbox_gateway import SandboxPaymentGateway
from app.shared_kernel.presentation.dependencies import (
    get_cloud_services,
    get_company_context,
    get_mail_adapter,
    get_payment_gateway,
    require_company_permission,
    require_platform_admin,
)
from app.shared_kernel.presentation.exception_handlers import raise_http_from_domain

router = APIRouter(tags=["platform"])


class ProvisionCompanyRequest(BaseModel):
    slug: str = Field(
        ..., min_length=3, max_length=40, pattern=r"^[a-z0-9][a-z0-9-]{1,38}[a-z0-9]$"
    )
    name: str = Field(..., min_length=2, max_length=120)
    industry: str = Field(..., min_length=2, max_length=64)
    owner_email: str = Field(..., min_length=4, max_length=160)
    plan_code: str = PlanCode.GROWTH.value


class MonthlyCloseRequest(BaseModel):
    billing_month: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}$")


class MarkOverdueRequest(BaseModel):
    as_of_date: date | None = None


class CompanyStatusUpdateRequest(BaseModel):
    status: Literal["active", "suspended"]


class PlanUpdateRequest(BaseModel):
    monthly_price_cents: int | None = Field(default=None, ge=0)
    max_branches: int | None = Field(default=None, ge=1)
    description: str | None = None


class UnifiedPaymentSimulateRequest(BaseModel):
    flow_type: str = Field(..., pattern=r"^(order|commission_invoice|subscription|lookup)$")
    reference_id: str
    intent_id: str
    event_type: str = Field(..., pattern=r"^payment\.(succeeded|failed|refunded)$")
    idempotency_key: str = Field(..., min_length=4, max_length=128)
    plan_code: str | None = None


@router.get("/api/directory")
def public_directory(cloud: CloudServices = Depends(get_cloud_services)) -> dict[str, Any]:
    return {
        "plans": SqlAlchemyPlanRepository().list_plans(),
        "companies": SqlAlchemyCompanyRepository().list_companies(),
        "cloud_provider": cloud.provider,
        "mailpit_ui_url": get_settings().mailpit_ui_url,
    }


@router.get("/api/platform/overview")
def platform_overview(
    _admin: AuthPrincipal = Depends(require_platform_admin),
    cloud: CloudServices = Depends(get_cloud_services),
) -> dict[str, Any]:
    return {
        "cloud_provider": cloud.provider,
        "plans": SqlAlchemyPlanRepository().list_plans(),
        "companies": SqlAlchemyCompanyRepository().list_companies(),
        "revenue": SqlAlchemyBillingRepository().platform_revenue_summary(),
    }


@router.post("/api/platform/companies", status_code=201)
def provision_company(
    body: ProvisionCompanyRequest,
    _admin: AuthPrincipal = Depends(require_platform_admin),
) -> dict[str, Any]:
    from app.bootstrap.seed import initialize_company_workspace

    try:
        ctx = SqlAlchemyCompanyRepository().create_company_with_schema(
            slug=body.slug,
            name=body.name,
            industry=body.industry,
            owner_email=body.owner_email,
            plan_code=body.plan_code,
        )
        initialize_company_workspace(ctx)
        return {
            "id": str(ctx.company_id),
            "slug": ctx.slug,
            "name": ctx.name,
            "industry": ctx.industry,
            "schema_name": ctx.schema_name,
            "plan_code": ctx.plan_code,
            "enabled_modules": sorted(m.value for m in ctx.enabled_modules),
        }
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.patch("/api/platform/companies/{company_id}/status")
def update_company_status(
    company_id: UUID,
    body: CompanyStatusUpdateRequest,
    _admin: AuthPrincipal = Depends(require_platform_admin),
) -> dict[str, Any]:
    try:
        return SqlAlchemyCompanyRepository().update_company_status(company_id, body.status)
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.patch("/api/platform/plans/{plan_code}")
def update_plan(
    plan_code: str,
    body: PlanUpdateRequest,
    _admin: AuthPrincipal = Depends(require_platform_admin),
) -> dict[str, Any]:
    try:
        return SqlAlchemyPlanRepository().update_plan(
            plan_code, body.model_dump(exclude_unset=True)
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.post("/api/platform/billing/close-month")
def trigger_platform_monthly_close(
    body: MonthlyCloseRequest,
    _admin: AuthPrincipal = Depends(require_platform_admin),
) -> dict[str, Any]:
    invoices = close_month_for_all_companies(body.billing_month)
    return {"issued_count": len(invoices), "invoices": invoices}


@router.post("/api/platform/billing/mark-overdue")
def mark_overdue_billing_invoices(
    body: MarkOverdueRequest | None = None,
    _admin: AuthPrincipal = Depends(require_platform_admin),
) -> dict[str, Any]:
    as_of = body.as_of_date if body else None
    rows = SqlAlchemyBillingRepository().mark_overdue_invoices(as_of)
    return {"overdue_count": len(rows), "invoices": rows}


@router.get("/api/platform/migrations/status")
def platform_migrations_status(
    _admin: AuthPrincipal = Depends(require_platform_admin),
) -> dict[str, Any]:
    return get_migration_status()


@router.post("/api/platform/migrations/run")
def platform_migrations_run(
    _admin: AuthPrincipal = Depends(require_platform_admin),
) -> dict[str, Any]:
    return run_all_migrations()


@router.get("/api/admin/billing")
def company_billing_overview(
    ctx: CompanyContext = Depends(get_company_context),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.COMPANY_BILLING)),
) -> dict[str, Any]:
    data = SqlAlchemyBillingRepository().list_company_billing(ctx.company_id)
    data["plan_code"] = ctx.plan_code
    data["max_branches"] = ctx.max_branches
    data["enabled_modules"] = sorted(m.value for m in ctx.enabled_modules)
    data["available_plans"] = SqlAlchemyPlanRepository().list_plans()
    return data


@router.post("/api/admin/billing/close-month")
def company_generate_monthly_invoice(
    body: MonthlyCloseRequest,
    ctx: CompanyContext = Depends(get_company_context),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.COMPANY_BILLING)),
) -> dict[str, Any]:
    try:
        return SqlAlchemyBillingRepository().generate_monthly_invoice(
            ctx.company_id, ctx.slug, body.billing_month
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.post("/api/payments/webhook")
async def unified_payment_webhook(
    request: Request,
    x_sandbox_signature: str = Header(..., alias="X-Sandbox-Signature"),
    ctx: CompanyContext = Depends(get_company_context),
    gateway: SandboxPaymentGateway = Depends(get_payment_gateway),
    mail: SmtpMailAdapter = Depends(get_mail_adapter),
) -> dict[str, Any]:
    raw_body = await request.body()
    use_case = UnifiedPaymentWebhookUseCase(gateway, mail)
    try:
        return use_case.execute(ctx, raw_body, x_sandbox_signature)
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.post("/api/payments/sandbox/simulate")
def simulate_unified_payment(
    body: UnifiedPaymentSimulateRequest,
    ctx: CompanyContext = Depends(get_company_context),
    gateway: SandboxPaymentGateway = Depends(get_payment_gateway),
    mail: SmtpMailAdapter = Depends(get_mail_adapter),
) -> dict[str, Any]:
    raw = json.dumps(body.model_dump()).encode("utf-8")
    sig = gateway.sign_webhook_payload(raw)
    use_case = UnifiedPaymentWebhookUseCase(gateway, mail)
    try:
        result = use_case.execute(ctx, raw, sig)
        result["hmac_signature_preview"] = f"{sig[:16]}...{sig[-8:]}"
        return result
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.get("/api/admin/billing/invoices/{invoice_id}/printable", response_class=HTMLResponse)
def company_printable_commission_invoice(
    invoice_id: UUID,
    ctx: CompanyContext = Depends(get_company_context),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.COMPANY_BILLING)),
) -> HTMLResponse:
    repo = SqlAlchemyBillingRepository()
    try:
        inv = repo.get_invoice(invoice_id)
        if inv["company_id"] != str(ctx.company_id):
            raise NotFoundError("Monthly commission invoice not found")
        return HTMLResponse(
            content=repo.render_printable_invoice_html(inv, ctx.name, ctx.slug),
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
    payload = {
        "flow_type": "commission_invoice",
        "reference_id": str(invoice_id),
        "intent_id": f"pi_comm_{str(invoice_id)[:8]}",
        "event_type": "payment.succeeded",
        "idempotency_key": f"comm-pay-{invoice_id}",
    }
    raw = json.dumps(payload).encode("utf-8")
    sig = gateway.sign_webhook_payload(raw)
    try:
        return UnifiedPaymentWebhookUseCase(gateway, mail).execute(ctx, raw, sig)
    except DomainError as exc:
        raise_http_from_domain(exc)
