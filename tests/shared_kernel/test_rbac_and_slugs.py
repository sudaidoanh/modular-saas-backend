from __future__ import annotations

from datetime import date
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
