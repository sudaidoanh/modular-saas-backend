from __future__ import annotations

import json
from datetime import date
from typing import Any
from uuid import UUID

from app.platform.billing.application.monthly_close_cli import close_month_for_all_companies
from app.platform.billing.infrastructure.repository import SqlAlchemyBillingRepository
from app.platform.companies.infrastructure.repository import SqlAlchemyCompanyRepository
from app.platform.payments.application.use_cases import UnifiedPaymentWebhookUseCase
from app.platform.plans.infrastructure.repository import SqlAlchemyPlanRepository
from app.shared_kernel.domain.exceptions import AuthorizationError, NotFoundError
from app.shared_kernel.domain.ports import MailPort, PaymentGatewayPort
from app.shared_kernel.domain.value_objects import CompanyContext
from app.shared_kernel.infrastructure.config import get_settings
from app.shared_kernel.infrastructure.db.migrations import (
    get_migration_status,
    run_control_migrations,
)


class PlatformApplicationService:
    def __init__(
        self,
        plans: SqlAlchemyPlanRepository | None = None,
        companies: SqlAlchemyCompanyRepository | None = None,
        billing: SqlAlchemyBillingRepository | None = None,
    ) -> None:
        self._plans = plans or SqlAlchemyPlanRepository()
        self._companies = companies or SqlAlchemyCompanyRepository()
        self._billing = billing or SqlAlchemyBillingRepository()

    def get_public_directory(self, cloud_provider: str, mailpit_ui_url: str) -> dict[str, Any]:
        return {
            "plans": self._plans.list_plans(),
            "companies": self._companies.list_companies(),
            "cloud_provider": cloud_provider,
            "mailpit_ui_url": mailpit_ui_url,
        }

    def get_platform_overview(self, cloud_provider: str) -> dict[str, Any]:
        return {
            "cloud_provider": cloud_provider,
            "plans": self._plans.list_plans(),
            "companies": self._companies.list_companies(),
            "revenue": self._billing.platform_revenue_summary(),
        }

    def list_companies_paginated(
        self,
        *,
        q: str | None = None,
        status: str | None = None,
        plan_code: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        return self._companies.list_companies_paginated(
            q=q,
            status=status,
            plan_code=plan_code,
            page=page,
            page_size=page_size,
        )

    def provision_company(
        self,
        slug: str,
        name: str,
        industry: str,
        owner_email: str,
        plan_code: str,
    ) -> dict[str, Any]:
        from app.bootstrap.seed import initialize_company_workspace

        ctx = self._companies.create_company_with_schema(
            slug=slug,
            name=name,
            industry=industry,
            owner_email=owner_email,
            plan_code=plan_code,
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
            "version_lock": 1,
        }

    def update_company_status(
        self,
        company_id: UUID,
        status: str,
        expected_version: int | None = None,
    ) -> dict[str, Any]:
        return self._companies.update_company_status(
            company_id, status, expected_version=expected_version
        )

    def update_plan(self, plan_code: str, updates: dict[str, Any]) -> dict[str, Any]:
        return self._plans.update_plan(plan_code, updates)

    def trigger_monthly_close(self, billing_month: str | None) -> dict[str, Any]:
        invoices = close_month_for_all_companies(billing_month)
        return {"issued_count": len(invoices), "invoices": invoices}

    def mark_overdue_invoices(self, as_of_date: date | None) -> dict[str, Any]:
        rows = self._billing.mark_overdue_invoices(as_of_date)
        return {"overdue_count": len(rows), "invoices": rows}

    def get_migrations_status(self) -> dict[str, Any]:
        return get_migration_status()

    def run_migrations(self) -> dict[str, Any]:
        """Platform Admin runs control-plane (public) migrations ONLY — never tenant DDL."""
        return run_control_migrations()

    def get_company_billing_overview(self, ctx: CompanyContext) -> dict[str, Any]:
        data = self._billing.list_company_billing(ctx.company_id)
        sub_details = self._companies.get_company_subscription_details(ctx.company_id)
        data["plan_code"] = ctx.plan_code
        data["max_branches"] = ctx.max_branches
        data["module_discount_pct"] = sub_details["module_discount_pct"]
        data["registered_at"] = sub_details["registered_at"]
        data["billing_anchor_day"] = sub_details["billing_anchor_day"]
        data["next_billing_at"] = sub_details["next_billing_at"]
        data["plan_status"] = sub_details["plan_status"]
        data["plan_cancelled_at"] = sub_details["plan_cancelled_at"]
        data["plan_purge_after"] = sub_details["plan_purge_after"]
        data["plan_days_remaining"] = sub_details["plan_days_remaining"]
        data["enabled_modules"] = sorted(m.value for m in ctx.enabled_modules)
        data["available_plans"] = self._plans.list_plans()
        data["module_catalog"] = self._companies.list_company_module_catalog(ctx)
        data["retention_notices"] = self._companies.list_retention_notices(ctx.company_id)
        return data

    def subscribe_company_module(self, ctx: CompanyContext, module_code: str) -> dict[str, Any]:
        return self._companies.subscribe_module(ctx, module_code)

    def cancel_company_module(self, ctx: CompanyContext, module_code: str) -> dict[str, Any]:
        return self._companies.cancel_module(ctx, module_code)

    def restore_company_module(self, ctx: CompanyContext, module_code: str) -> dict[str, Any]:
        return self._companies.restore_module(ctx, module_code)

    def cancel_company_plan(self, ctx: CompanyContext) -> dict[str, Any]:
        return self._companies.cancel_plan(ctx)

    def restore_company_plan(self, ctx: CompanyContext) -> dict[str, Any]:
        return self._companies.restore_plan(ctx)

    def generate_company_monthly_invoice(
        self, ctx: CompanyContext, billing_month: str | None
    ) -> dict[str, Any]:
        return self._billing.generate_monthly_invoice(ctx.company_id, ctx.slug, billing_month)

    def render_company_printable_invoice(self, ctx: CompanyContext, invoice_id: UUID) -> str:
        inv = self._billing.get_invoice(invoice_id)
        if inv["company_id"] != str(ctx.company_id):
            raise NotFoundError("Monthly commission invoice not found")
        return self._billing.render_printable_invoice_html(inv, ctx.name, ctx.slug)

    def handle_payment_webhook(
        self,
        ctx: CompanyContext,
        raw_body: bytes,
        signature: str,
        gateway: PaymentGatewayPort,
        mail: MailPort,
    ) -> dict[str, Any]:
        return UnifiedPaymentWebhookUseCase(gateway, mail).execute(ctx, raw_body, signature)

    def simulate_payment(
        self,
        ctx: CompanyContext,
        payload: dict[str, Any],
        gateway: PaymentGatewayPort,
        mail: MailPort,
    ) -> dict[str, Any]:
        if get_settings().environment.strip().lower() == "production":
            raise AuthorizationError("Sandbox payment simulation is disabled in production")
        raw = json.dumps(payload).encode("utf-8")
        sig = gateway.sign_webhook_payload(raw)
        result = UnifiedPaymentWebhookUseCase(gateway, mail).execute(ctx, raw, sig)
        result["hmac_signature_preview"] = f"{sig[:16]}...{sig[-8:]}"
        return result

    def pay_commission_invoice(
        self,
        ctx: CompanyContext,
        invoice_id: UUID,
        gateway: PaymentGatewayPort,
        mail: MailPort,
    ) -> dict[str, Any]:
        payload = {
            "flow_type": "commission_invoice",
            "reference_id": str(invoice_id),
            "intent_id": f"pi_comm_{str(invoice_id)[:8]}",
            "event_type": "payment.succeeded",
            "idempotency_key": f"comm-pay-{invoice_id}",
        }
        raw = json.dumps(payload).encode("utf-8")
        sig = gateway.sign_webhook_payload(raw)
        return UnifiedPaymentWebhookUseCase(gateway, mail).execute(ctx, raw, sig)
