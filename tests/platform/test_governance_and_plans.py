from __future__ import annotations

from uuid import uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.platform.companies.infrastructure.repository import SqlAlchemyCompanyRepository
from app.platform.plans.infrastructure.repository import SqlAlchemyPlanRepository
from app.shared_kernel.domain.constants import Permission, Role
from app.shared_kernel.domain.exceptions import ValidationError
from app.shared_kernel.domain.value_objects import (
    AuthPrincipal,
    MembershipClaim,
    has_permission,
)
from app.shared_kernel.presentation.dependencies import enforce_branch_scope
from tests.conftest import login_as


def test_team_manage_permission_and_enforce_branch_scope() -> None:
    assert Permission.TEAM_MANAGE == "team:manage"
    assert not has_permission(Role.PLATFORM_ADMIN, Permission.TEAM_MANAGE)
    assert has_permission(Role.COMPANY_OWNER, Permission.TEAM_MANAGE)
    assert not has_permission(Role.BRANCH_MANAGER, Permission.TEAM_MANAGE)
    assert not has_permission(Role.ACCOUNTANT, Permission.TEAM_MANAGE)
    assert not has_permission(Role.SELLER, Permission.TEAM_MANAGE)
    assert not has_permission(Role.CUSTOMER_SERVICE, Permission.TEAM_MANAGE)

    branch_a = str(uuid4())
    branch_b = str(uuid4())

    platform_admin = AuthPrincipal(
        user_id=uuid4(),
        email="platform@nexus.dev",
        full_name="Platform Admin",
        is_platform_admin=True,
        memberships={},
    )
    for target in (None, branch_a, branch_b):
        with pytest.raises(HTTPException) as plat_exc:
            enforce_branch_scope(platform_admin, "kuro-group", target)
        assert plat_exc.value.status_code == 403

    company_wide_owner = AuthPrincipal(
        user_id=uuid4(),
        email="owner@kuro.dev",
        full_name="Company Owner",
        is_platform_admin=False,
        memberships={"kuro-group": MembershipClaim(role=Role.COMPANY_OWNER, branch_id=None)},
    )
    assert enforce_branch_scope(company_wide_owner, "kuro-group", None) is None
    assert enforce_branch_scope(company_wide_owner, "kuro-group", branch_a) == branch_a
    assert enforce_branch_scope(company_wide_owner, "kuro-group", branch_b) == branch_b

    scoped_manager = AuthPrincipal(
        user_id=uuid4(),
        email="manager@kuro.dev",
        full_name="Branch Manager",
        is_platform_admin=False,
        memberships={"kuro-group": MembershipClaim(role=Role.BRANCH_MANAGER, branch_id=branch_a)},
    )
    # None defaults to actor's assigned branch scope
    assert enforce_branch_scope(scoped_manager, "kuro-group", None) == branch_a
    # Matching branch passes
    assert enforce_branch_scope(scoped_manager, "kuro-group", branch_a) == branch_a
    # Mismatched branch raises 403
    with pytest.raises(HTTPException) as exc_info:
        enforce_branch_scope(scoped_manager, "kuro-group", branch_b)
    assert exc_info.value.status_code == 403
    assert branch_a in str(exc_info.value.detail)
    assert branch_b in str(exc_info.value.detail)


def test_platform_company_suspend_and_reactivate(client: TestClient) -> None:
    repo = SqlAlchemyCompanyRepository()
    volt = repo.get_active_company_by_slug("volt-labs")

    platform_token = login_as(client, "platform@nexus.dev")
    owner_token = login_as(client, "owner@kuro.dev")
    platform_headers = {"Authorization": f"Bearer {platform_token}"}
    owner_headers = {"Authorization": f"Bearer {owner_token}"}

    # Non-platform user gets 403
    forbidden = client.patch(
        f"/api/platform/companies/{volt.company_id}/status",
        headers=owner_headers,
        json={"status": "suspended"},
    )
    assert forbidden.status_code == 403

    # Unknown company returns 404
    missing = client.patch(
        f"/api/platform/companies/{uuid4()}/status",
        headers=platform_headers,
        json={"status": "suspended"},
    )
    assert missing.status_code == 404

    # Invalid status payload returns 422
    invalid = client.patch(
        f"/api/platform/companies/{volt.company_id}/status",
        headers=platform_headers,
        json={"status": "archived"},
    )
    assert invalid.status_code == 422

    # Repository-level validation rejects unsupported status
    with pytest.raises(ValidationError):
        repo.update_company_status(volt.company_id, "archived")

    try:
        # Suspend volt-labs
        suspended = client.patch(
            f"/api/platform/companies/{volt.company_id}/status",
            headers=platform_headers,
            json={"status": "suspended"},
        )
        assert suspended.status_code == 200, suspended.text
        body = suspended.json()
        assert body["id"] == str(volt.company_id)
        assert body["slug"] == "volt-labs"
        assert body["status"] == "suspended"

        # Suspended company portal returns 404
        portal_blocked = client.get("/api/portal", headers={"X-Company-Slug": "volt-labs"})
        assert portal_blocked.status_code == 404

        # Reactivate volt-labs
        reactivated = client.patch(
            f"/api/platform/companies/{volt.company_id}/status",
            headers=platform_headers,
            json={"status": "active"},
        )
        assert reactivated.status_code == 200, reactivated.text
        assert reactivated.json()["status"] == "active"

        # Reactivated company portal returns 200
        portal_restored = client.get("/api/portal", headers={"X-Company-Slug": "volt-labs"})
        assert portal_restored.status_code == 200
        assert portal_restored.json()["company"]["slug"] == "volt-labs"
    finally:
        repo.update_company_status(volt.company_id, "active")


def test_platform_plan_update_and_restore(client: TestClient) -> None:
    plan_repo = SqlAlchemyPlanRepository()
    original = plan_repo.get_plan("starter")
    assert original is not None

    platform_token = login_as(client, "platform@nexus.dev")
    owner_token = login_as(client, "owner@kuro.dev")
    platform_headers = {"Authorization": f"Bearer {platform_token}"}
    owner_headers = {"Authorization": f"Bearer {owner_token}"}

    # Non-platform user gets 403
    forbidden = client.patch(
        "/api/platform/plans/starter",
        headers=owner_headers,
        json={"max_branches": 4},
    )
    assert forbidden.status_code == 403

    # Unknown plan returns 404
    missing = client.patch(
        "/api/platform/plans/nonexistent-plan",
        headers=platform_headers,
        json={"max_branches": 4},
    )
    assert missing.status_code == 404

    # Validation errors return 422
    bad_branches = client.patch(
        "/api/platform/plans/starter",
        headers=platform_headers,
        json={"max_branches": 0},
    )
    assert bad_branches.status_code == 422

    bad_price = client.patch(
        "/api/platform/plans/starter",
        headers=platform_headers,
        json={"monthly_price_cents": -100},
    )
    assert bad_price.status_code == 422

    bad_desc = client.patch(
        "/api/platform/plans/starter",
        headers=platform_headers,
        json={"description": "   "},
    )
    assert bad_desc.status_code == 422

    bad_discount = client.patch(
        "/api/platform/plans/starter",
        headers=platform_headers,
        json={"module_discount_pct": 95},
    )
    assert bad_discount.status_code == 422

    try:
        updated_desc = "Updated Starter plan for multi-branch pilots."
        resp = client.patch(
            "/api/platform/plans/starter",
            headers=platform_headers,
            json={
                "max_branches": 5,
                "module_discount_pct": 10,
                "description": updated_desc,
            },
        )
        assert resp.status_code == 200, resp.text
        updated = resp.json()
        assert updated["code"] == "starter"
        assert updated["max_branches"] == 5
        assert updated["module_discount_pct"] == 10
        assert updated["description"] == updated_desc
        assert updated["monthly_price_cents"] == original["monthly_price_cents"]

        # Verify persisted in DB
        fetched = plan_repo.get_plan("starter")
        assert fetched is not None
        assert fetched["max_branches"] == 5
        assert fetched["module_discount_pct"] == 10
        assert fetched["description"] == updated_desc

        # Also update monthly_price_cents
        price_resp = client.patch(
            "/api/platform/plans/starter",
            headers=platform_headers,
            json={"monthly_price_cents": 3500},
        )
        assert price_resp.status_code == 200, price_resp.text
        assert price_resp.json()["monthly_price_cents"] == 3500
    finally:
        plan_repo.update_plan(
            "starter",
            {
                "monthly_price_cents": original["monthly_price_cents"],
                "max_branches": original["max_branches"],
                "module_discount_pct": original["module_discount_pct"],
                "description": original["description"],
            },
        )
