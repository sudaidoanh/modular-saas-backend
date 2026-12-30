from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import jwt
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from psycopg.errors import ReadOnlySqlTransaction
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.platform.companies.infrastructure.repository import SqlAlchemyCompanyRepository
from app.shared_kernel.domain.constants import DB_OWNER_ROLE, AuthRealm
from app.shared_kernel.domain.exceptions import AuthenticationError
from app.shared_kernel.domain.value_objects import AuthPrincipal
from app.shared_kernel.infrastructure.config import get_settings
from app.shared_kernel.infrastructure.db.session import (
    owner_company_read_session,
    owner_transaction,
)
from app.shared_kernel.infrastructure.security.jwt_service import (
    create_access_token,
    decode_access_token,
)
from app.shared_kernel.infrastructure.security.principal_repository import (
    SqlAlchemyPrincipalRepository,
)
from app.shared_kernel.presentation.dependencies import (
    enforce_branch_scope,
    get_current_principal,
)
from tests.conftest import login_as


def test_platform_admin_blocked_from_all_tenant_admin_endpoints(client: TestClient) -> None:
    platform_token = login_as(client, "platform@nexus.dev")
    headers = {
        "Authorization": f"Bearer {platform_token}",
        "X-Company-Slug": "kuro-group",
    }

    tenant_endpoints = [
        "/api/admin/dashboard",
        "/api/admin/branches",
        "/api/admin/products",
        "/api/admin/categories",
        "/api/admin/orders",
        "/api/admin/billing",
        "/api/admin/team",
        "/api/admin/isolation-proof",
        "/api/admin/inventory",
        "/api/admin/accounting/journals",
        "/api/admin/hrm/employees",
        "/api/admin/blog",
        "/api/admin/lookup/records",
        "/api/admin/audit/logs",
        "/api/admin/messages/contacts",
        "/api/admin/messages",
        "/api/admin/support/tickets",
    ]
    for path in tenant_endpoints:
        resp = client.get(path, headers=headers)
        assert resp.status_code == 403, (
            f"Expected 403 for platform admin on {path}, got {resp.status_code}: {resp.text}"
        )
        assert "isolated" in resp.json()["detail"].lower()


def test_tenant_user_blocked_from_all_platform_endpoints(client: TestClient) -> None:
    owner_token = login_as(client, "owner@kuro.dev")
    headers = {"Authorization": f"Bearer {owner_token}"}

    platform_endpoints = [
        "/api/platform/overview",
        "/api/platform/companies",
        "/api/platform/migrations/status",
        "/api/platform/messages/contacts",
        "/api/platform/messages",
        "/api/platform/support/tickets",
        "/api/platform/support/kanban",
    ]
    for path in platform_endpoints:
        resp = client.get(path, headers=headers)
        assert resp.status_code == 403, (
            f"Expected 403 for tenant user on {path}, got {resp.status_code}: {resp.text}"
        )
        assert "isolated" in resp.json()["detail"].lower()


def test_cross_realm_login_rejected_and_jwt_realm_claim_enforced(client: TestClient) -> None:
    # 1. Platform user signing into tenant realm -> 403
    plat_on_tenant = client.post(
        "/api/auth/login",
        headers={"X-Auth-Realm": "tenant", "X-Company-Slug": "kuro-group"},
        json={"email": "platform@nexus.dev", "password": "DemoPass123!"},
    )
    assert plat_on_tenant.status_code == 403, plat_on_tenant.text

    # 2. Tenant user signing into platform realm -> 403
    tenant_on_plat = client.post(
        "/api/auth/login",
        headers={"X-Auth-Realm": "platform"},
        json={"email": "owner@kuro.dev", "password": "DemoPass123!"},
    )
    assert tenant_on_plat.status_code == 403, tenant_on_plat.text

    # 3. Tenant user signing into foreign company workspace -> 403
    wrong_tenant = client.post(
        "/api/auth/login",
        headers={"X-Auth-Realm": "tenant", "X-Company-Slug": "volt-labs"},
        json={"email": "owner@kuro.dev", "password": "DemoPass123!"},
    )
    assert wrong_tenant.status_code == 403, wrong_tenant.text

    # 4. Valid realm-scoped logins succeed and include realm in JWT + serialized user
    plat_ok = client.post(
        "/api/auth/login",
        headers={"X-Auth-Realm": "platform"},
        json={"email": "platform@nexus.dev", "password": "DemoPass123!"},
    )
    assert plat_ok.status_code == 200, plat_ok.text
    assert plat_ok.json()["user"]["realm"] == AuthRealm.PLATFORM.value

    tenant_ok = client.post(
        "/api/auth/login",
        headers={"X-Auth-Realm": "tenant", "X-Company-Slug": "kuro-group"},
        json={"email": "owner@kuro.dev", "password": "DemoPass123!"},
    )
    assert tenant_ok.status_code == 200, tenant_ok.text
    assert tenant_ok.json()["user"]["realm"] == AuthRealm.TENANT.value

    settings = get_settings()
    plat_payload = jwt.decode(
        plat_ok.json()["access_token"], settings.jwt_secret, algorithms=["HS256"]
    )
    assert plat_payload["realm"] == AuthRealm.PLATFORM.value
    tenant_payload = jwt.decode(
        tenant_ok.json()["access_token"], settings.jwt_secret, algorithms=["HS256"]
    )
    assert tenant_payload["realm"] == AuthRealm.TENANT.value

    # 5. Tampered JWT where realm contradicts is_platform_admin must be rejected
    now = datetime.now(UTC)
    mismatched_token = str(
        jwt.encode(
            {
                "token_use": "access",
                "sub": str(uuid4()),
                "email": "spoof@nexus.dev",
                "full_name": "Spoofed Principal",
                "is_platform_admin": True,
                "realm": AuthRealm.TENANT.value,
                "memberships": {},
                "iat": int(now.timestamp()),
                "exp": int((now + timedelta(minutes=10)).timestamp()),
            },
            settings.jwt_secret,
            algorithm="HS256",
        )
    )
    with pytest.raises(AuthenticationError):
        decode_access_token(mismatched_token)

    # /api/auth/me exposes realm
    me_resp = client.get(
        "/api/auth/me",
        headers={"Authorization": f"Bearer {tenant_ok.json()['access_token']}"},
    )
    assert me_resp.status_code == 200, me_resp.text
    assert me_resp.json()["realm"] == AuthRealm.TENANT.value


def test_inviting_platform_admin_to_tenant_team_blocked(client: TestClient) -> None:
    owner_token = login_as(client, "owner@kuro.dev")
    headers = {
        "Authorization": f"Bearer {owner_token}",
        "X-Company-Slug": "kuro-group",
    }
    resp = client.post(
        "/api/admin/team",
        headers=headers,
        json={
            "email": "platform@nexus.dev",
            "full_name": "Platform Operator",
            "password": "SomePassword123!",
            "role": "seller",
        },
    )
    assert resp.status_code in {400, 409}, resp.text
    assert (
        "Platform administrator accounts cannot be added to tenant workspaces"
        in resp.json()["detail"]
    )


def test_owner_transaction_and_owner_company_read_session_enforcement(client: TestClient) -> None:
    # 1. owner_transaction() connects as msb_owner (NOSUPERUSER, NOBYPASSRLS)
    with owner_transaction() as conn:
        row = conn.execute(
            text(
                "SELECT current_user, r.rolsuper, r.rolbypassrls "
                "FROM pg_roles r WHERE r.rolname = current_user"
            )
        ).one()
        assert str(row[0]) == DB_OWNER_ROLE
        assert bool(row[1]) is False
        assert bool(row[2]) is False

    # 2. owner_company_read_session() is fail-closed scoped and strictly READ ONLY
    ctx = SqlAlchemyCompanyRepository().get_active_company_by_slug("kuro-group")
    with owner_company_read_session(ctx) as conn:
        role_user = str(conn.execute(text("SELECT current_user")).scalar_one())
        assert role_user == DB_OWNER_ROLE
        branch_count = int(conn.execute(text("SELECT COUNT(*) FROM branches")).scalar_one())
        assert branch_count >= 1

        with pytest.raises(DBAPIError) as exc_info:
            conn.execute(
                text(
                    "INSERT INTO branches (id, company_id, code, name) "
                    "VALUES (:id, :cid, :code, :name)"
                ),
                {
                    "id": uuid4(),
                    "cid": ctx.company_id,
                    "code": f"RO-{uuid4().hex[:6]}",
                    "name": "Should Fail Read Only",
                },
            )
        assert isinstance(exc_info.value.orig, ReadOnlySqlTransaction)


def test_platform_admin_blocked_403_before_disabled_module_402(client: TestClient) -> None:
    platform_token = login_as(client, "platform@nexus.dev")
    resp = client.get(
        "/api/admin/hrm/employees",
        headers={
            "Authorization": f"Bearer {platform_token}",
            "X-Company-Slug": "volt-labs",
        },
    )
    assert resp.status_code == 403, f"Expected 403 (not 402), got {resp.status_code}: {resp.text}"
    assert "isolated" in resp.json()["detail"].lower()


def test_cors_preflight_allows_x_auth_realm_header(client: TestClient) -> None:
    for origin in ("http://platform.localhost:5173", "http://kuro-group.localhost:5173"):
        resp = client.options(
            "/api/auth/login",
            headers={
                "Origin": origin,
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "content-type, x-auth-realm",
            },
        )
        assert resp.status_code == 200, resp.text
        allow_headers = resp.headers.get("access-control-allow-headers", "")
        assert "x-auth-realm" in allow_headers.lower(), f"Missing X-Auth-Realm in {allow_headers!r}"


def test_get_current_principal_rejects_stale_token_realm(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id = uuid4()
    tenant_token = create_access_token(
        AuthPrincipal(
            user_id=user_id,
            email="promoted@nexus.dev",
            full_name="Promoted Account",
            is_platform_admin=False,
            memberships={},
        )
    )
    db_platform_principal = AuthPrincipal(
        user_id=user_id,
        email="promoted@nexus.dev",
        full_name="Promoted Account",
        is_platform_admin=True,
        memberships={},
    )
    monkeypatch.setattr(
        SqlAlchemyPrincipalRepository,
        "load_principal",
        lambda _self, _uid: db_platform_principal,
    )
    with pytest.raises(HTTPException) as exc_info:
        get_current_principal(f"Bearer {tenant_token}")
    assert exc_info.value.status_code == 401
    assert exc_info.value.detail == "Token realm no longer matches account"


def test_enforce_branch_scope_rejects_platform_admin() -> None:
    platform_principal = AuthPrincipal(
        user_id=uuid4(),
        email="platform@nexus.dev",
        full_name="Platform Operator",
        is_platform_admin=True,
        memberships={},
    )
    with pytest.raises(HTTPException) as exc_info:
        enforce_branch_scope(platform_principal, "kuro-group", None)
    assert exc_info.value.status_code == 403
    assert "Platform accounts are isolated from tenant workspaces" in str(exc_info.value.detail)
