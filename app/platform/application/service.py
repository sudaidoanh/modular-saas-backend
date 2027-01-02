from __future__ import annotations

import json
from datetime import date
from typing import Any
from uuid import UUID

from app.modules.accounting import public as accounting_public
from app.organization.branches import public as branches_public
from app.organization.workspace import public as workspace_public
from app.platform.billing import public as billing_public
from app.platform.companies import public as companies_public
from app.platform.payments import public as payments_public
from app.platform.plans import public as plans_public
from app.shared_kernel.domain.constants import AuthRealm, ModuleKey
from app.shared_kernel.domain.exceptions import (
    AuthenticationError,
    AuthorizationError,
    NotFoundError,
)
from app.shared_kernel.domain.ports import (
    AppSettingsPort,
    MailPort,
    MigrationRunnerPort,
    NotificationHubPort,
    OutboxQueueMetricsPort,
    PaymentGatewayPort,
    PrincipalRepositoryPort,
    TokenServicePort,
)
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext


class PlatformApplicationService:
    def __init__(
        self,
        *,
        settings: AppSettingsPort,
        migrations: MigrationRunnerPort,
        outbox_queue: OutboxQueueMetricsPort,
        notification_hub: NotificationHubPort,
        token_service: TokenServicePort,
        principals: PrincipalRepositoryPort,
        payment_gateway: PaymentGatewayPort,
        mail: MailPort,
    ) -> None:
        self._settings = settings
        self._migrations = migrations
        self._outbox_queue = outbox_queue
        self._notification_hub = notification_hub
        self._token_service = token_service
        self._principals = principals
        self._payment_gateway = payment_gateway
        self._mail = mail

    def get_public_directory(
        self,
        cloud_provider: str | None = None,
        mailpit_ui_url: str | None = None,
    ) -> dict[str, Any]:
        return {
            "plans": plans_public.list_plans(),
            "companies": companies_public.list_companies_with_subscriptions(),
            "cloud_provider": (
                cloud_provider if cloud_provider is not None else self._settings.cloud_provider
            ),
            "mailpit_ui_url": (
                mailpit_ui_url if mailpit_ui_url is not None else self._settings.mailpit_ui_url
            ),
        }

    def get_platform_overview(self, cloud_provider: str) -> dict[str, Any]:
        return {
            "cloud_provider": cloud_provider,
            "plans": plans_public.list_plans(),
            "companies": companies_public.list_companies_with_subscriptions(),
            "revenue": billing_public.platform_revenue_summary(),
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
        return companies_public.list_companies_paginated(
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
        ctx = companies_public.create_company_with_schema(
            slug=slug,
            name=name,
            industry=industry,
            owner_email=owner_email,
            plan_code=plan_code,
        )
        branches_public.ensure_default_branch(ctx)
        workspace_public.ensure_default_workspace_config(
            ctx,
            brand_name=ctx.name,
            tagline=f"Modular {ctx.industry} enterprise portal",
        )
        if ctx.has_module(ModuleKey.ACCOUNTING):
            accounting_public.ensure_default_chart_of_accounts(ctx)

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
        self._notification_hub.publish_platform(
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
        result = companies_public.update_company_status(
            company_id, status, expected_version=expected_version
        )
        new_status = str(result.get("status", status))
        slug = str(result.get("slug", company_id))
        self._notification_hub.publish_platform(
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
        return plans_public.update_plan(plan_code, updates)

    def trigger_monthly_close(self, billing_month: str | None) -> dict[str, Any]:
        invoices = billing_public.close_month_for_all_companies(billing_month)
        self._notification_hub.publish_platform(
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
        rows = billing_public.mark_overdue_invoices(as_of_date)
        return {"overdue_count": len(rows), "invoices": rows}

    def get_migrations_status(self) -> dict[str, Any]:
        return self._migrations.get_migration_status()

    def run_migrations(self) -> dict[str, Any]:
        """Platform Admin runs control-plane (public) migrations ONLY — never tenant DDL."""
        return self._migrations.run_control_migrations()

    def get_company_billing_overview(self, ctx: CompanyContext) -> dict[str, Any]:
        data = billing_public.list_company_billing(ctx.company_id)
        sub_details = companies_public.get_company_subscription_details(ctx.company_id)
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
        data["available_plans"] = plans_public.list_plans()
        data["module_catalog"] = companies_public.list_company_module_catalog(ctx)
        data["retention_notices"] = companies_public.list_retention_notices(ctx.company_id)
        return data

    def authenticate_ws_principal(self, token: str | None) -> AuthPrincipal:
        if not token or not token.strip():
            raise AuthenticationError("Missing authentication token")
        decoded = self._token_service.decode_access_token(token.strip())
        principal = self._principals.load_principal(decoded.user_id)
        if principal is None:
            raise AuthenticationError("User account no longer exists")
        if decoded.realm != principal.realm:
            raise AuthenticationError("Token realm no longer matches account")
        if not principal.is_platform_admin or principal.realm != AuthRealm.PLATFORM:
            raise AuthorizationError("Forbidden: platform realm required")
        return principal

    def get_outbox_queue_telemetry(self) -> dict[str, Any]:
        return {
            **self._outbox_queue.get_metrics(include_company_details=False),
            "connections": self._notification_hub.connection_stats(),
        }

    def list_platform_notifications(
        self,
        *,
        limit: int = 30,
        user_id: str | None = None,
        role: str | None = None,
    ) -> dict[str, Any]:
        return {
            "unread_count": self._notification_hub.unread_count(
                "platform", user_id=user_id, role=role
            ),
            "notifications": self._notification_hub.list_notifications(
                "platform", limit=limit, user_id=user_id, role=role
            ),
        }

    def mark_platform_notifications_read(self) -> dict[str, int]:
        return {"marked_read": self._notification_hub.mark_all_read("platform")}

    def subscribe_company_module(self, ctx: CompanyContext, module_code: str) -> dict[str, Any]:
        result = companies_public.subscribe_module(ctx, module_code)
        self._notification_hub.publish_tenant(
            ctx.slug,
            "module.subscribed",
            "Module Subscribed",
            f"Enabled module '{module_code}' for {ctx.name}.",
            severity="success",
            metadata={"module_code": module_code},
        )
        return result

    def cancel_company_module(self, ctx: CompanyContext, module_code: str) -> dict[str, Any]:
        result = companies_public.cancel_module(ctx, module_code)
        self._notification_hub.publish_tenant(
            ctx.slug,
            "module.cancelled",
            "Module Cancelled",
            f"Scheduled cancellation for module '{module_code}' (30-day retention window active).",
            severity="warning",
            metadata={"module_code": module_code},
        )
        return result

    def restore_company_module(self, ctx: CompanyContext, module_code: str) -> dict[str, Any]:
        result = companies_public.restore_module(ctx, module_code)
        self._notification_hub.publish_tenant(
            ctx.slug,
            "module.restored",
            "Module Restored",
            f"Restored module '{module_code}' before data purge deadline.",
            severity="success",
            metadata={"module_code": module_code},
        )
        return result

    def cancel_company_plan(self, ctx: CompanyContext) -> dict[str, Any]:
        result = companies_public.cancel_company_subscription(ctx)
        self._notification_hub.publish_tenant(
            ctx.slug,
            "plan.cancelled",
            "Plan Cancelled",
            f"Scheduled cancellation for plan '{ctx.plan_code}' (30-day retention window active).",
            severity="warning",
            metadata={"plan_code": ctx.plan_code},
        )
        return result

    def restore_company_plan(self, ctx: CompanyContext) -> dict[str, Any]:
        result = companies_public.restore_company_subscription(ctx)
        self._notification_hub.publish_tenant(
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
        return billing_public.generate_monthly_invoice(ctx.company_id, ctx.slug, billing_month)

    def render_company_printable_invoice(self, ctx: CompanyContext, invoice_id: UUID) -> str:
        inv = billing_public.get_invoice_by_id(invoice_id)
        if inv["company_id"] != str(ctx.company_id):
            raise NotFoundError("Monthly commission invoice not found")
        return billing_public.render_printable_invoice_html(inv, ctx.name, ctx.slug)

    def handle_payment_webhook(
        self,
        ctx: CompanyContext,
        raw_body: bytes,
        signature: str,
        gateway: PaymentGatewayPort | None = None,
        mail: MailPort | None = None,
    ) -> dict[str, Any]:
        effective_gateway = gateway if gateway is not None else self._payment_gateway
        effective_mail = mail if mail is not None else self._mail
        return payments_public.process_unified_webhook(
            ctx, raw_body, signature, effective_gateway, effective_mail
        )

    def simulate_payment(
        self,
        ctx: CompanyContext,
        payload: dict[str, Any],
        gateway: PaymentGatewayPort | None = None,
        mail: MailPort | None = None,
    ) -> dict[str, Any]:
        if self._settings.environment.strip().lower() == "production":
            raise AuthorizationError("Sandbox payment simulation is disabled in production")
        effective_gateway = gateway if gateway is not None else self._payment_gateway
        effective_mail = mail if mail is not None else self._mail
        raw = json.dumps(payload).encode("utf-8")
        sig = effective_gateway.sign_webhook_payload(raw)
        result = payments_public.process_unified_webhook(
            ctx, raw, sig, effective_gateway, effective_mail
        )
        result["hmac_signature_preview"] = f"{sig[:16]}...{sig[-8:]}"
        return result

    def pay_commission_invoice(
        self,
        ctx: CompanyContext,
        invoice_id: UUID,
        gateway: PaymentGatewayPort | None = None,
        mail: MailPort | None = None,
    ) -> dict[str, Any]:
        effective_gateway = gateway if gateway is not None else self._payment_gateway
        effective_mail = mail if mail is not None else self._mail
        payload = {
            "flow_type": "commission_invoice",
            "reference_id": str(invoice_id),
            "intent_id": f"pi_comm_{str(invoice_id)[:8]}",
            "event_type": "payment.succeeded",
            "idempotency_key": f"comm-pay-{invoice_id}",
        }
        raw = json.dumps(payload).encode("utf-8")
        sig = effective_gateway.sign_webhook_payload(raw)
        return payments_public.process_unified_webhook(
            ctx, raw, sig, effective_gateway, effective_mail
        )
