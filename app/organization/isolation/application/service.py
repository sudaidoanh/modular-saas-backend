from __future__ import annotations

from typing import Any

from app.organization.branches.public import list_branches
from app.organization.isolation.domain.ports import IsolationRepositoryPort
from app.organization.workspace.public import get_workspace_config
from app.platform.billing.public import list_company_billing
from app.platform.companies.public import (
    get_company_subscription_details,
    list_retention_notices,
)
from app.shared_kernel.domain.ports import AppSettingsPort, CloudServicesPort
from app.shared_kernel.domain.value_objects import (
    AuthPrincipal,
    CompanyContext,
    permissions_for_role,
)


def _safe_secret_info(cloud: CloudServicesPort, secret_name: str) -> dict[str, Any]:
    try:
        return cloud.secrets.describe_secret(secret_name)
    except Exception as exc:
        return {"provider": cloud.provider, "status": "unreachable", "detail": str(exc)}


class IsolationApplicationService:
    def __init__(
        self,
        isolation: IsolationRepositoryPort,
        *,
        settings: AppSettingsPort,
    ) -> None:
        self._isolation = isolation
        self._settings = settings

    def get_health(self, cloud_provider: str) -> dict[str, Any]:
        return {
            "status": "ok",
            "cloud_provider": cloud_provider,
            "mailpit_ui_url": self._settings.mailpit_ui_url,
        }

    def check_readiness(self) -> bool:
        return self._isolation.check_db_ready()

    def get_pool_metrics(self) -> dict[str, Any]:
        return self._isolation.get_db_pool_metrics()

    def get_redis_status(self) -> dict[str, Any]:
        return self._isolation.get_redis_status()

    def get_admin_dashboard(
        self,
        ctx: CompanyContext,
        principal: AuthPrincipal,
        cloud: CloudServicesPort,
    ) -> dict[str, Any]:
        stats = self._isolation.get_dashboard_stats(ctx)
        billing = list_company_billing(ctx.company_id)
        sub_details = get_company_subscription_details(ctx.company_id)
        retention_notices = list_retention_notices(ctx.company_id)
        role = principal.role_for_company(ctx.slug)
        claim = principal.memberships.get(ctx.slug) if not principal.is_platform_admin else None
        return {
            "company": {
                "id": str(ctx.company_id),
                "slug": ctx.slug,
                "name": ctx.name,
                "industry": ctx.industry,
                "schema_name": ctx.schema_name,
                "plan_code": ctx.plan_code,
                "max_branches": ctx.max_branches,
                "module_discount_pct": sub_details["module_discount_pct"],
                "enabled_modules": sorted(m.value for m in ctx.enabled_modules),
            },
            "retention_notices": retention_notices,
            "branches": list_branches(ctx),
            "metrics": {
                **stats,
                "current_month_commission_1pct_cents": billing["current_month_estimated_fee_cents"],
            },
            "billing_summary": {
                "current_billing_month": billing["current_billing_month"],
                "next_settlement_date": billing["next_settlement_date"],
                "estimated_1pct_fee_cents": billing["current_month_estimated_fee_cents"],
                "unpaid_invoices": sum(
                    1 for i in billing["invoices"] if i["status"] in ("issued", "overdue")
                ),
            },
            "cloud": {
                "provider": cloud.provider,
                "secret_metadata": _safe_secret_info(cloud, self._settings.aws_jwt_secret_name),
            },
            "ui_config": get_workspace_config(ctx),
            "actor": {
                "email": principal.email,
                "full_name": principal.full_name,
                "role": role.value if role else None,
                "branch_scope_id": principal.branch_scope_for(ctx.slug),
                "is_temp_maintenance": claim.is_temp_maintenance if claim else False,
                "expires_at": claim.expires_at if claim else None,
                "permissions": sorted(p.value for p in permissions_for_role(role)) if role else [],
            },
        }

    def get_isolation_proof(self, ctx: CompanyContext) -> dict[str, Any]:
        return self._isolation.run_isolation_proof(ctx)
