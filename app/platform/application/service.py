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
from app.shared_kernel.domain.constants import AuthRealm
from app.shared_kernel.domain.exceptions import (
    AuthenticationError,
    AuthorizationError,
    NotFoundError,
)
from app.shared_kernel.domain.ports import MailPort, PaymentGatewayPort
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext
from app.shared_kernel.infrastructure.config import get_settings
from app.shared_kernel.infrastructure.db.migrations import (
    get_migration_status,
    run_control_migrations,
)
from app.shared_kernel.infrastructure.realtime.dynamic_outbox_queue import dynamic_outbox_queue
from app.shared_kernel.infrastructure.realtime.ws_hub import notification_hub
from app.shared_kernel.infrastructure.security.jwt_service import decode_access_token
from app.shared_kernel.infrastructure.security.principal_repository import (
    SqlAlchemyPrincipalRepository,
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
        result = {
            "id": str(ctx.company_id),
            "slug": ctx.slug,
            "name": ctx.name,
            "industry": ctx.industry,
            "schema_name": ctx.schema_name,
            "plan_code": ctx.plan_code,
            "enabled_modules": sorted(m.value for m in ctx.enabled_modules),
            "version_lock": 1,
        }
        notification_hub.publish_platform(
            "company.provisioned",
            "Company Provisioned",
            f"Provisioned tenant workspace '{ctx.name}' ({ctx.slug}) on plan '{ctx.plan_code}'.",
            severity="success",
            metadata={
                "company_id": str(ctx.company_id),
                "slug": ctx.slug,
                "plan_code": ctx.plan_code,
            },
        )
        return result

    def update_company_status(
        self,
        company_id: UUID,
        status: str,
        expected_version: int | None = None,
    ) -> dict[str, Any]:
        result = self._companies.update_company_status(
            company_id, status, expected_version=expected_version
        )
        new_status = str(result.get("status", status))
        slug = str(result.get("slug", company_id))
        notification_hub.publish_platform(
            "company.status_changed",
            "Company Status Updated",
            f"Tenant '{slug}' status changed to '{new_status}'.",
            severity="info" if new_status == "active" else "warning",
            metadata={
                "company_id": str(company_id),
                "slug": slug,
                "status": new_status,
            },
        )
        return result

    def update_plan(self, plan_code: str, updates: dict[str, Any]) -> dict[str, Any]:
        return self._plans.update_plan(plan_code, updates)

    def trigger_monthly_close(self, billing_month: str | None) -> dict[str, Any]:
        invoices = close_month_for_all_companies(billing_month)
        notification_hub.publish_platform(
            "billing.monthly_close",
            "Monthly Billing Close Completed",
            (
                f"Generated {len(invoices)} monthly billing invoice(s) "
                f"for {billing_month or 'latest'}."
            ),
            severity="info",
            metadata={
                "billing_month": billing_month,
                "issued_count": len(invoices),
            },
        )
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

    def authenticate_ws_principal(self, token: str | None) -> AuthPrincipal:
        if not token or not token.strip():
            raise AuthenticationError("Missing authentication token")
        decoded = decode_access_token(token.strip())
        principal = SqlAlchemyPrincipalRepository().load_principal(decoded.user_id)
        if principal is None:
            raise AuthenticationError("User account no longer exists")
        if decoded.realm != principal.realm:
            raise AuthenticationError("Token realm no longer matches account")
        if not principal.is_platform_admin or principal.realm != AuthRealm.PLATFORM:
            raise AuthorizationError("Forbidden: platform realm required")
        return principal

    def get_outbox_queue_telemetry(self) -> dict[str, Any]:
        return {
            **dynamic_outbox_queue.get_metrics(include_company_details=False),
            "connections": notification_hub.connection_stats(),
        }

    def list_platform_notifications(
        self,
        *,
        limit: int = 30,
        user_id: str | None = None,
        role: str | None = None,
    ) -> dict[str, Any]:
        return {
            "unread_count": notification_hub.unread_count("platform", user_id=user_id, role=role),
            "notifications": notification_hub.list_notifications(
                "platform", limit=limit, user_id=user_id, role=role
            ),
        }

    def mark_platform_notifications_read(self) -> dict[str, int]:
        return {"marked_read": notification_hub.mark_all_read("platform")}

    def subscribe_company_module(self, ctx: CompanyContext, module_code: str) -> dict[str, Any]:
        result = self._companies.subscribe_module(ctx, module_code)
        notification_hub.publish_tenant(
            ctx.slug,
            "module.subscribed",
            "Module Subscribed",
            f"Enabled module '{module_code}' for {ctx.name}.",
            severity="success",
            metadata={"module_code": module_code},
        )
        return result

    def cancel_company_module(self, ctx: CompanyContext, module_code: str) -> dict[str, Any]:
        result = self._companies.cancel_module(ctx, module_code)
        notification_hub.publish_tenant(
            ctx.slug,
            "module.cancelled",
            "Module Cancelled",
            f"Scheduled cancellation for module '{module_code}' (30-day retention window active).",
            severity="warning",
            metadata={"module_code": module_code},
        )
        return result

    def restore_company_module(self, ctx: CompanyContext, module_code: str) -> dict[str, Any]:
        result = self._companies.restore_module(ctx, module_code)
        notification_hub.publish_tenant(
            ctx.slug,
            "module.restored",
            "Module Restored",
            f"Restored module '{module_code}' before data purge deadline.",
            severity="success",
            metadata={"module_code": module_code},
        )
        return result

    def cancel_company_plan(self, ctx: CompanyContext) -> dict[str, Any]:
        result = self._companies.cancel_plan(ctx)
        notification_hub.publish_tenant(
            ctx.slug,
            "plan.cancelled",
            "Plan Cancelled",
            f"Scheduled cancellation for plan '{ctx.plan_code}' (30-day retention window active).",
            severity="warning",
            metadata={"plan_code": ctx.plan_code},
        )
        return result

    def restore_company_plan(self, ctx: CompanyContext) -> dict[str, Any]:
        result = self._companies.restore_plan(ctx)
        notification_hub.publish_tenant(
            ctx.slug,
            "plan.restored",
            "Plan Restored",
            f"Restored subscription plan '{ctx.plan_code}'.",
            severity="success",
            metadata={"plan_code": ctx.plan_code},
        )
        return result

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
