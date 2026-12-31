from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from scripts.check_architecture import scan_tree

from app.organization.audit.application.service import AuditApplicationService
from app.organization.audit.presentation import router as audit_router
from app.organization.audit.presentation import ws_router as audit_ws_router
from app.organization.audit.presentation.validators import require_company_wide_outbox_scope
from app.organization.branches.application.service import BranchApplicationService
from app.organization.branches.presentation import router as branches_router
from app.organization.branches.presentation import schemas as branch_schemas
from app.organization.branches.presentation.validators import (
    require_company_wide_branch_creation,
)
from app.organization.customer_portal.application.service import CustomerPortalApplicationService
from app.organization.customer_portal.presentation import router as customer_portal_router
from app.organization.customer_portal.presentation import schemas as customer_portal_schemas
from app.organization.customer_portal.presentation.validators import normalize_customer_email
from app.organization.identity.application.service import IdentityApplicationService
from app.organization.identity.presentation import router as identity_router
from app.organization.identity.presentation import schemas as identity_schemas
from app.organization.identity.presentation.validators import (
    validate_company_role,
    validate_not_self_revoke,
    validate_team_invite_input,
    validate_team_update_input,
)
from app.organization.isolation.application.service import IsolationApplicationService
from app.organization.isolation.presentation import router as isolation_router
from app.organization.maintenance.application.service import MaintenanceApplicationService
from app.organization.maintenance.presentation import router as maintenance_router
from app.organization.maintenance.presentation import schemas as maintenance_schemas
from app.organization.maintenance.presentation.validators import (
    validate_technician_email_and_ttl,
    validate_traceable_module_code,
)
from app.organization.workspace.application.service import WorkspaceApplicationService
from app.organization.workspace.presentation import router as workspace_router
from app.organization.workspace.presentation import schemas as workspace_schemas
from app.platform.companies.infrastructure.repository import SqlAlchemyCompanyRepository
from app.shared_kernel.domain.constants import Role
from app.shared_kernel.domain.exceptions import ValidationError
from app.shared_kernel.domain.value_objects import AuthPrincipal, MembershipClaim

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_organization_tier_passes_architecture_scanner() -> None:
    violations = scan_tree(
        REPO_ROOT,
        scopes=["app/shared_kernel", "app/platform", "app/organization"],
    )
    assert violations == [], f"Unexpected architecture violations: {violations}"


def test_organization_schemas_and_routers_exist_with_expected_routes() -> None:
    assert hasattr(branch_schemas, "BranchCreateRequest")
    assert hasattr(branch_schemas, "BranchUpdateRequest")
    assert hasattr(workspace_schemas, "WorkspaceLayoutUpdateRequest")
    assert hasattr(workspace_schemas, "WorkspaceUiUpdateRequest")
    for name in ("LoginRequest", "ChangePasswordRequest", "TeamInviteRequest", "TeamUpdateRequest"):
        assert hasattr(identity_schemas, name)
    assert hasattr(customer_portal_schemas, "CustomerOtpRequest")
    assert hasattr(customer_portal_schemas, "CustomerOtpVerifyRequest")
    for name in (
        "TechnicianCreateRequest",
        "TechnicianExpiryUpdateRequest",
        "AccessRequestCreateRequest",
        "AccessRequestApproveRequest",
        "AccessRequestReviewNoteRequest",
    ):
        assert hasattr(maintenance_schemas, name)

    assert len(branches_router.router.routes) == 5
    assert len(workspace_router.router.routes) == 10
    assert len(isolation_router.router.routes) == 5
    assert len(identity_router.router.routes) == 8
    assert len(customer_portal_router.router.routes) == 4
    assert len(audit_router.router.routes) == 8
    assert len(audit_ws_router.router.routes) == 1
    assert len(maintenance_router.router.routes) == 11


def test_organization_validators_enforce_scope_and_domain_invariants() -> None:
    branch_scoped = AuthPrincipal(
        user_id=uuid4(),
        email="mgr@kuro.dev",
        full_name="Branch Manager",
        is_platform_admin=False,
        memberships={
            "kuro-group": MembershipClaim(role=Role.BRANCH_MANAGER, branch_id=str(uuid4()))
        },
    )
    company_wide = AuthPrincipal(
        user_id=uuid4(),
        email="owner@kuro.dev",
        full_name="Company Owner",
        is_platform_admin=False,
        memberships={"kuro-group": MembershipClaim(role=Role.COMPANY_OWNER, branch_id=None)},
    )

    require_company_wide_branch_creation(company_wide, "kuro-group")
    with pytest.raises(HTTPException) as exc_branch:
        require_company_wide_branch_creation(branch_scoped, "kuro-group")
    assert exc_branch.value.status_code == 403

    require_company_wide_outbox_scope(company_wide, "kuro-group")
    with pytest.raises(HTTPException) as exc_outbox:
        require_company_wide_outbox_scope(branch_scoped, "kuro-group")
    assert exc_outbox.value.status_code == 403

    assert validate_company_role("seller") == Role.SELLER
    with pytest.raises(ValidationError):
        validate_company_role("platform_admin")
    with pytest.raises(ValidationError):
        validate_company_role("maintenance_tech")

    actor_id = uuid4()
    with pytest.raises(ValidationError):
        validate_not_self_revoke(actor_id, actor_id)
    with pytest.raises(ValidationError):
        validate_team_invite_input("bad-email", "Name", "seller", None)
    with pytest.raises(ValidationError):
        validate_team_update_input(actor_id, uuid4(), "seller", str(uuid4()), True)

    assert normalize_customer_email("  Alice@Example.TEST ") == "alice@example.test"
    with pytest.raises(ValidationError):
        normalize_customer_email("nope")

    assert validate_traceable_module_code("Commerce") == "commerce"
    with pytest.raises(ValidationError):
        validate_traceable_module_code("unknown_module")
    validate_technician_email_and_ttl("tech@kuro.dev", "Tech Name", 3)
    with pytest.raises(ValidationError):
        validate_technician_email_and_ttl("tech@kuro.dev", "Tech Name", 99)


def test_organization_application_services_read_paths() -> None:
    ctx = SqlAlchemyCompanyRepository().get_active_company_by_slug("kuro-group")

    branches = BranchApplicationService().list_branches(ctx)
    assert len(branches) >= 1

    layout = WorkspaceApplicationService().get_layout(ctx)
    assert layout["slug"] == "kuro-group"

    assert IsolationApplicationService().check_readiness() is True
    proof = IsolationApplicationService().get_isolation_proof(ctx)
    assert proof["layer_3_force_rls"]["passed"] is True

    team = IdentityApplicationService().list_team(ctx)
    assert any(m["email"] == "owner@kuro.dev" for m in team)

    orders = CustomerPortalApplicationService().list_orders(ctx, "nobody-exists@example.test")
    assert orders == []

    logs, total = AuditApplicationService().list_logs_paginated(ctx, page=1, page_size=5)
    assert isinstance(logs, list)
    assert total >= len(logs)

    techs = MaintenanceApplicationService().list_technicians(ctx)
    assert isinstance(techs, list)


def test_health_ready_hides_raw_exception_details(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _boom(_self: IsolationApplicationService) -> bool:
        raise RuntimeError("psycopg://secret-password@db:5432/internal")

    monkeypatch.setattr(IsolationApplicationService, "check_readiness", _boom)
    resp = client.get("/api/health/ready")
    assert resp.status_code == 503
    body = resp.json()
    assert body["detail"] == "DB not ready"
    assert body["request_id"] == resp.headers["X-Request-ID"]
    assert "secret-password" not in resp.text
