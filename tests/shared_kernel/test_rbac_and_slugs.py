from __future__ import annotations

from datetime import date

import pytest

from app.platform.billing.infrastructure.repository import (
    calculate_commission_cents,
    first_day_of_next_month,
)
from app.shared_kernel.domain.constants import Permission, Role
from app.shared_kernel.domain.value_objects import has_permission, schema_name_for_company


def test_company_schema_rbac_and_commission_math() -> None:
    assert schema_name_for_company("kuro-group") == "company_kuro_group"
    with pytest.raises(ValueError):
        schema_name_for_company("bad; DROP TABLE users;--")

    assert has_permission(Role.PLATFORM_ADMIN, Permission.PLATFORM_MANAGE)
    assert not has_permission(Role.COMPANY_OWNER, Permission.PLATFORM_MANAGE)
    assert has_permission(Role.COMPANY_OWNER, Permission.COMPANY_BILLING)
    assert has_permission(Role.ACCOUNTANT, Permission.ACCOUNTING_WRITE)
    assert not has_permission(Role.SELLER, Permission.ACCOUNTING_WRITE)

    # 1% GMV commission math & 1st-of-month settlement due date
    assert calculate_commission_cents(24500) == 245
    assert calculate_commission_cents(9999) == 100
    assert first_day_of_next_month("2026-12") == date(2027, 1, 1)
    assert first_day_of_next_month("2026-04") == date(2026, 5, 1)
