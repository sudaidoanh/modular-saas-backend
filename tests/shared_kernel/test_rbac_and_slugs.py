from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import pytest

from app.platform.billing.infrastructure.repository import (
    calculate_commission_cents,
    first_day_of_next_month,
)
from app.shared_kernel.domain.constants import (
    DB_OWNER_ROLE,
    AuthRealm,
    ModuleKey,
    Permission,
    Role,
)
from app.shared_kernel.domain.rules import (
    DEFAULT_FREE_MODULES,
    DEFAULT_RETENTION_DAYS,
    MODULE_DEPENDENCIES,
    RETENTION_WARNING_DAYS,
    add_calendar_months,
    calculate_discounted_module_price,
    days_remaining_until,
)
from app.shared_kernel.domain.value_objects import (
    AuthPrincipal,
    MembershipClaim,
    has_permission,
    schema_name_for_company,
)


def test_company_schema_rbac_and_commission_math() -> None:
    assert schema_name_for_company("kuro-group") == "company_kuro_group"
    with pytest.raises(ValueError):
        schema_name_for_company("bad; DROP TABLE users;--")

    assert DB_OWNER_ROLE == "msb_owner"
    assert ModuleKey.INVENTORY == "inventory"

    assert has_permission(Role.PLATFORM_ADMIN, Permission.PLATFORM_MANAGE)
    assert not has_permission(Role.PLATFORM_ADMIN, Permission.DASHBOARD_VIEW)
    assert not has_permission(Role.PLATFORM_ADMIN, Permission.TEAM_MANAGE)
    assert not has_permission(Role.COMPANY_OWNER, Permission.PLATFORM_MANAGE)
    assert has_permission(Role.COMPANY_OWNER, Permission.COMPANY_BILLING)
    assert has_permission(Role.ACCOUNTANT, Permission.ACCOUNTING_WRITE)
    assert not has_permission(Role.SELLER, Permission.ACCOUNTING_WRITE)
    assert has_permission(Role.COMPANY_OWNER, Permission.MAINTENANCE_MANAGE)
    assert has_permission(Role.COMPANY_OWNER, Permission.MAINTENANCE_TRACE)
    assert has_permission(Role.MAINTENANCE_TECH, Permission.DASHBOARD_VIEW)
    assert has_permission(Role.MAINTENANCE_TECH, Permission.MAINTENANCE_TRACE)
    assert not has_permission(Role.MAINTENANCE_TECH, Permission.MAINTENANCE_MANAGE)
    assert not has_permission(Role.MAINTENANCE_TECH, Permission.CATALOG_WRITE)
    assert not has_permission(Role.MAINTENANCE_TECH, Permission.ORDERS_MANAGE)
    assert not has_permission(Role.MAINTENANCE_TECH, Permission.TEAM_MANAGE)
    assert not has_permission(Role.MAINTENANCE_TECH, Permission.BRANCHES_MANAGE)
    assert not has_permission(Role.MAINTENANCE_TECH, Permission.COMPANY_BILLING)

    platform_principal = AuthPrincipal(
        user_id=uuid4(),
        email="platform@nexus.dev",
        full_name="Platform Operator",
        is_platform_admin=True,
        memberships={"kuro-group": MembershipClaim(role=Role.COMPANY_OWNER)},
    )
    assert platform_principal.realm == AuthRealm.PLATFORM
    assert platform_principal.role_for_company("kuro-group") is None
    assert platform_principal.branch_scope_for("kuro-group") is None
    assert not platform_principal.can("kuro-group", Permission.DASHBOARD_VIEW)
    assert not platform_principal.can("kuro-group", Permission.PLATFORM_MANAGE)

    tenant_principal = AuthPrincipal(
        user_id=uuid4(),
        email="owner@kuro.dev",
        full_name="Kuro Owner",
        is_platform_admin=False,
        memberships={"kuro-group": MembershipClaim(role=Role.COMPANY_OWNER)},
    )
    assert tenant_principal.realm == AuthRealm.TENANT
    assert tenant_principal.role_for_company("kuro-group") == Role.COMPANY_OWNER
    assert tenant_principal.can("kuro-group", Permission.DASHBOARD_VIEW)
    assert not tenant_principal.can("kuro-group", Permission.PLATFORM_MANAGE)

    # 1% GMV commission math & 1st-of-month settlement due date
    assert calculate_commission_cents(24500) == 245
    assert calculate_commission_cents(9999) == 100
    assert first_day_of_next_month("2026-12") == date(2027, 1, 1)
    assert first_day_of_next_month("2026-04") == date(2026, 5, 1)


def test_modular_pricing_retention_and_calendar_month_rules() -> None:
    assert ModuleKey.BLOG in DEFAULT_FREE_MODULES
    assert len(DEFAULT_FREE_MODULES) == 1
    assert MODULE_DEPENDENCIES[ModuleKey.INVENTORY] == (ModuleKey.COMMERCE,)
    assert DEFAULT_RETENTION_DAYS == 30
    assert RETENTION_WARNING_DAYS == 7

    # Discounted module pricing: 0%, 15%, 30%
    assert calculate_discounted_module_price(4900, 0) == 4900
    assert calculate_discounted_module_price(4900, 15) == 4165
    assert calculate_discounted_module_price(4900, 30) == 3430
    assert calculate_discounted_module_price(0, 30) == 0

    with pytest.raises(ValueError):
        calculate_discounted_module_price(-1, 10)
    with pytest.raises(ValueError):
        calculate_discounted_module_price(1000, -5)
    with pytest.raises(ValueError):
        calculate_discounted_module_price(1000, 91)

    # Calendar month clamping: Jan 31 -> Feb 28 -> Mar 31 (and leap year Feb 29)
    jan_31 = datetime(2026, 1, 31, 14, 30, tzinfo=UTC)
    feb_28 = add_calendar_months(jan_31, 1, anchor_day=31)
    assert feb_28 == datetime(2026, 2, 28, 14, 30, tzinfo=UTC)
    mar_31 = add_calendar_months(feb_28, 1, anchor_day=31)
    assert mar_31 == datetime(2026, 3, 31, 14, 30, tzinfo=UTC)
    back_jan_31 = add_calendar_months(feb_28, -1, anchor_day=31)
    assert back_jan_31 == jan_31

    leap_jan_31 = datetime(2024, 1, 31, 9, 0, tzinfo=UTC)
    assert add_calendar_months(leap_jan_31, 1, anchor_day=31) == datetime(
        2024, 2, 29, 9, 0, tzinfo=UTC
    )

    # Days remaining ceiling & floor at 0
    now = datetime(2026, 5, 1, 12, 0, tzinfo=UTC)
    assert days_remaining_until(now + timedelta(days=7), now) == 7
    assert days_remaining_until(now + timedelta(days=6, hours=1), now) == 7
    assert days_remaining_until(now + timedelta(hours=1), now) == 1
    assert days_remaining_until(now, now) == 0
    assert days_remaining_until(now - timedelta(days=2), now) == 0
