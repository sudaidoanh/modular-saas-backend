from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from starlette.websockets import WebSocketDisconnect

from app.organization.maintenance.infrastructure.repository import (
    SqlAlchemyMaintenanceRepository,
)
from app.platform.companies.infrastructure.repository import SqlAlchemyCompanyRepository
from app.shared_kernel.infrastructure.cache.cache_service import cache_service
from app.shared_kernel.infrastructure.db.session import (
    company_read_only_session,
    company_session,
    control_session,
)
from app.shared_kernel.infrastructure.realtime.ws_hub import notification_hub
from tests.conftest import login_as


def _kuro_ctx():
    return SqlAlchemyCompanyRepository().get_active_company_by_slug("kuro-group")


def _cleanup_tech_user(email: str) -> None:
    ctx = _kuro_ctx()
    with control_session() as conn:
        uid = conn.execute(
            text("SELECT id FROM public.users WHERE lower(email) = lower(:email)"),
            {"email": email},
        ).scalar_one_or_none()
        if uid is not None:
            conn.execute(
                text("DELETE FROM public.company_memberships WHERE user_id = :uid"),
                {"uid": uid},
            )
            conn.execute(
                text("DELETE FROM public.users WHERE id = :uid"),
                {"uid": uid},
            )
    if uid is not None:
        with company_session(ctx) as conn:
            conn.execute(
                text("DELETE FROM maintenance_access_requests WHERE technician_user_id = :uid"),
                {"uid": uid},
            )


def _owner_headers(client: TestClient) -> dict[str, str]:
    token = login_as(client, "owner@kuro.dev")
    return {"Authorization": f"Bearer {token}", "X-Company-Slug": "kuro-group"}


def test_company_read_only_session_blocks_writes_at_postgres_layer(client: TestClient) -> None:
    assert client.get("/api/health/live").status_code == 200
    ctx = _kuro_ctx()

    with company_read_only_session(ctx) as conn:
        ro = str(conn.execute(text("SHOW transaction_read_only")).scalar_one())
        assert ro == "on"
        count = int(conn.execute(text("SELECT COUNT(*) FROM branches")).scalar_one())
        assert count >= 1

    with pytest.raises(DBAPIError) as insert_exc, company_read_only_session(ctx) as conn:
        conn.execute(
            text(
                "INSERT INTO branches (id, company_id, code, name) "
                "VALUES (:id, :cid, :code, 'RO-Violation')"
            ),
            {"id": uuid4(), "cid": ctx.company_id, "code": f"RO-{uuid4().hex[:6]}"},
        )
    assert "read-only" in str(insert_exc.value).lower()

    with pytest.raises(DBAPIError) as delete_exc, company_read_only_session(ctx) as conn:
        conn.execute(text("DELETE FROM audit_logs WHERE id = :id"), {"id": uuid4()})
    assert "read-only" in str(delete_exc.value).lower()


def test_technician_creation_rbac_ttl_and_conflicts(client: TestClient) -> None:
    owner_headers = _owner_headers(client)
    platform_token = login_as(client, "platform@nexus.dev")
    platform_headers = {"Authorization": f"Bearer {platform_token}", "X-Company-Slug": "kuro-group"}
    seller_token = login_as(client, "seller@kuro.dev")
    seller_headers = {"Authorization": f"Bearer {seller_token}", "X-Company-Slug": "kuro-group"}

    suffix = uuid4().hex[:8]
    tech_default_email = f"tech-def-{suffix}@kuro.dev"
    tech_custom_email = f"tech-cus-{suffix}@kuro.dev"
    tech_pw = "MaintPass123!"

    try:
        # Platform Admin & Seller cannot create technicians
        for forbidden_headers in (platform_headers, seller_headers):
            resp = client.post(
                "/api/admin/maintenance/technicians",
                headers=forbidden_headers,
                json={
                    "email": tech_default_email,
                    "full_name": "Blocked Tech",
                    "password": tech_pw,
                },
            )
            assert resp.status_code == 403, resp.text

        # Cannot invite platform admin as technician
        plat_conflict = client.post(
            "/api/admin/maintenance/technicians",
            headers=owner_headers,
            json={
                "email": "platform@nexus.dev",
                "full_name": "Platform Admin",
                "password": tech_pw,
            },
        )
        assert plat_conflict.status_code == 409, plat_conflict.text

        # Cannot overwrite existing non-maintenance member in company
        member_conflict = client.post(
            "/api/admin/maintenance/technicians",
            headers=owner_headers,
            json={
                "email": "seller@kuro.dev",
                "full_name": "Seller User",
                "password": tech_pw,
            },
        )
        assert member_conflict.status_code == 409, member_conflict.text

        # Default TTL = 3 days
        before_create = datetime.now(UTC)
        created_default = client.post(
            "/api/admin/maintenance/technicians",
            headers=owner_headers,
            json={
                "email": tech_default_email,
                "full_name": "Default TTL Tech",
                "password": tech_pw,
                "notes": "Trace order checkout latency",
            },
        )
        assert created_default.status_code == 201, created_default.text
        def_body = created_default.json()
        assert def_body["email"] == tech_default_email
        assert def_body["role"] == "maintenance_tech"
        assert def_body["is_temp_maintenance"] is True
        assert def_body["status"] == "active"
        assert def_body["is_expired"] is False
        assert def_body["is_revoked"] is False
        def_exp = datetime.fromisoformat(def_body["expires_at"])
        delta_days = (def_exp - before_create).total_seconds() / 86400
        assert 2.9 <= delta_days <= 3.1

        # Custom TTL = 5 days
        created_custom = client.post(
            "/api/admin/maintenance/technicians",
            headers=owner_headers,
            json={
                "email": tech_custom_email,
                "full_name": "Custom TTL Tech",
                "password": tech_pw,
                "ttl_days": 5,
            },
        )
        assert created_custom.status_code == 201, created_custom.text
        cus_body = created_custom.json()
        cus_exp = datetime.fromisoformat(cus_body["expires_at"])
        cus_delta = (cus_exp - before_create).total_seconds() / 86400
        assert 4.9 <= cus_delta <= 5.1

        # Extend expiry to 10 days
        extended = client.patch(
            f"/api/admin/maintenance/technicians/{def_body['user_id']}/expiry",
            headers=owner_headers,
            json={"ttl_days": 10},
        )
        assert extended.status_code == 200, extended.text
        ext_exp = datetime.fromisoformat(extended.json()["expires_at"])
        assert ext_exp > def_exp + timedelta(days=6)

        # List technicians contains both
        listed = client.get("/api/admin/maintenance/technicians", headers=owner_headers)
        assert listed.status_code == 200, listed.text
        emails = {t["email"] for t in listed.json()}
        assert tech_default_email in emails
        assert tech_custom_email in emails
    finally:
        _cleanup_tech_user(tech_default_email)
        _cleanup_tech_user(tech_custom_email)


def test_technician_strict_read_only_and_jit_trace_workflow(client: TestClient) -> None:
    owner_headers = _owner_headers(client)
    suffix = uuid4().hex[:8]
    tech_email = f"tech-jit-{suffix}@kuro.dev"
    other_tech_email = f"tech-other-{suffix}@kuro.dev"
    tech_pw = "MaintPass123!"

    try:
        # 1. Owner creates technician with ttl_days=2 (48h)
        created = client.post(
            "/api/admin/maintenance/technicians",
            headers=owner_headers,
            json={
                "email": tech_email,
                "full_name": "JIT Tech",
                "password": tech_pw,
                "ttl_days": 2,
            },
        )
        assert created.status_code == 201, created.text
        tech_info = created.json()
        tech_expires_at = datetime.fromisoformat(tech_info["expires_at"])

        other_created = client.post(
            "/api/admin/maintenance/technicians",
            headers=owner_headers,
            json={
                "email": other_tech_email,
                "full_name": "Other Tech",
                "password": tech_pw,
                "ttl_days": 2,
            },
        )
        assert other_created.status_code == 201, other_created.text

        # 2. Technician logs in on kuro-group with X-Auth-Realm: tenant
        login_resp = client.post(
            "/api/auth/login",
            headers={"X-Auth-Realm": "tenant", "X-Company-Slug": "kuro-group"},
            json={"email": tech_email, "password": tech_pw},
        )
        assert login_resp.status_code == 200, login_resp.text
        login_body = login_resp.json()
        membership = login_body["user"]["memberships"]["kuro-group"]
        assert membership["role"] == "maintenance_tech"
        assert membership["is_temp_maintenance"] is True
        assert membership["expires_at"] is not None

        tech_token = str(login_body["access_token"])
        tech_headers = {"Authorization": f"Bearer {tech_token}", "X-Company-Slug": "kuro-group"}

        # Dashboard returns actor.expires_at & actor.is_temp_maintenance
        dash = client.get("/api/admin/dashboard", headers=tech_headers)
        assert dash.status_code == 200, dash.text
        actor = dash.json()["actor"]
        assert actor["role"] == "maintenance_tech"
        assert actor["is_temp_maintenance"] is True
        assert actor["expires_at"] is not None

        # Fetch a real product ID for DELETE check
        products_resp = client.get("/api/admin/products", headers=owner_headers)
        assert products_resp.status_code == 200
        product_id = products_resp.json()[0]["id"]

        # ALL write/delete business & platform endpoints must return 403 for maintenance_tech
        assert client.get("/api/platform/companies", headers=tech_headers).status_code == 403
        assert (
            client.post(
                "/api/admin/products",
                headers=tech_headers,
                json={"sku": f"NO-{suffix}", "name": "Nope", "price_cents": 100, "stock_qty": 1},
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/api/admin/branches",
                headers=tech_headers,
                json={"code": f"NB-{suffix}", "name": "Nope Branch"},
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/api/admin/team",
                headers=tech_headers,
                json={
                    "email": f"nope-{suffix}@kuro.dev",
                    "full_name": "Nope",
                    "password": "TempPassword123!",
                    "role": "seller",
                },
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/api/admin/blog",
                headers=tech_headers,
                json={"slug": f"nope-{suffix}", "title": "Nope", "content_md": "Nope"},
            ).status_code
            == 403
        )
        assert (
            client.delete(
                f"/api/admin/products/{product_id}",
                headers=tech_headers,
            ).status_code
            == 403
        )

        # 3. Before approval, tracing commerce data & logs MUST return 403
        assert (
            client.get(
                "/api/admin/maintenance/trace/commerce/data",
                headers=tech_headers,
            ).status_code
            == 403
        )
        assert (
            client.get(
                "/api/admin/maintenance/trace/commerce/logs",
                headers=tech_headers,
            ).status_code
            == 403
        )

        # Owner can directly inspect trace data & logs without a grant
        owner_trace = client.get(
            "/api/admin/maintenance/trace/commerce/data",
            headers=owner_headers,
        )
        assert owner_trace.status_code == 200, owner_trace.text
        assert owner_trace.json()["read_only_transaction"] is True

        # 4. Technician submits request for commerce (requesting 120h > 48h tech TTL to test cap!)
        notification_hub.reset()
        req_resp = client.post(
            "/api/admin/maintenance/requests",
            headers=tech_headers,
            json={
                "module_code": "commerce",
                "reason": "Inspect stuck checkout orders",
                "requested_duration_hours": 120,
            },
        )
        assert req_resp.status_code == 201, req_resp.text
        req_data = req_resp.json()
        assert req_data["status"] == "pending"
        assert req_data["module_code"] == "commerce"
        request_id = req_data["id"]

        # Verify tenant notification published for request
        notifs = notification_hub.list_notifications("tenant:kuro-group")
        assert any(n["event_type"] == "maintenance.access_requested" for n in notifs)

        # Other technician cannot see first technician's requests
        other_token = login_as(client, other_tech_email, tech_pw)
        other_headers = {"Authorization": f"Bearer {other_token}", "X-Company-Slug": "kuro-group"}
        other_reqs = client.get("/api/admin/maintenance/requests", headers=other_headers)
        assert other_reqs.status_code == 200
        assert all(r["id"] != request_id for r in other_reqs.json())

        # Owner sees all requests with X-Total-Count
        owner_reqs = client.get("/api/admin/maintenance/requests", headers=owner_headers)
        assert owner_reqs.status_code == 200
        assert int(owner_reqs.headers["X-Total-Count"]) >= 1
        assert any(r["id"] == request_id for r in owner_reqs.json())

        # Reject workflow check on a separate request for accounting
        rej_req = client.post(
            "/api/admin/maintenance/requests",
            headers=tech_headers,
            json={"module_code": "accounting", "reason": "Wrong module"},
        )
        assert rej_req.status_code == 201
        rej_resp = client.post(
            f"/api/admin/maintenance/requests/{rej_req.json()['id']}/reject",
            headers=owner_headers,
            json={"review_note": "Not required for checkout issue"},
        )
        assert rej_resp.status_code == 200, rej_resp.text
        assert rej_resp.json()["status"] == "rejected"

        # Owner approves commerce request -> grant expires_at MUST be capped <= tech_expires_at
        approve_resp = client.post(
            f"/api/admin/maintenance/requests/{request_id}/approve",
            headers=owner_headers,
            json={"review_note": "Approved for read-only trace"},
        )
        assert approve_resp.status_code == 200, approve_resp.text
        approved = approve_resp.json()
        assert approved["status"] == "approved"
        assert approved["effective_status"] == "approved"
        grant_exp = datetime.fromisoformat(approved["expires_at"])
        assert grant_exp <= tech_expires_at + timedelta(seconds=1)

        # Verify WS notification on approval
        notifs_after = notification_hub.list_notifications("tenant:kuro-group")
        assert any(n["event_type"] == "maintenance.access_approved" for n in notifs_after)

        # Technician CAN now read commerce data & logs
        trace_data = client.get(
            "/api/admin/maintenance/trace/commerce/data",
            headers=tech_headers,
        )
        assert trace_data.status_code == 200, trace_data.text
        td_body = trace_data.json()
        assert td_body["module_code"] == "commerce"
        assert td_body["read_only_transaction"] is True
        table_names = {t["table_name"] for t in td_body["tables"]}
        assert "products" in table_names
        assert "orders" in table_names

        trace_logs = client.get(
            "/api/admin/maintenance/trace/commerce/logs",
            headers=tech_headers,
        )
        assert trace_logs.status_code == 200, trace_logs.text
        tl_body = trace_logs.json()
        assert tl_body["module_code"] == "commerce"
        assert tl_body["read_only_transaction"] is True
        assert isinstance(tl_body["audit_logs"], list)
        assert isinstance(tl_body["outbox_events"], list)

        # Accounting trace STILL returns 403
        assert (
            client.get(
                "/api/admin/maintenance/trace/accounting/data",
                headers=tech_headers,
            ).status_code
            == 403
        )

        # 5. Revoking the grant immediately blocks commerce trace with 403
        revoke_grant = client.post(
            f"/api/admin/maintenance/requests/{request_id}/revoke",
            headers=owner_headers,
            json={"review_note": "Investigation completed"},
        )
        assert revoke_grant.status_code == 200, revoke_grant.text
        assert revoke_grant.json()["status"] == "revoked"
        assert (
            client.get(
                "/api/admin/maintenance/trace/commerce/data",
                headers=tech_headers,
            ).status_code
            == 403
        )

        # 6a. Expiring tech account blocks existing JWT on ALL routes (401) AND fresh login (401)
        with control_session() as conn:
            conn.execute(
                text(
                    "UPDATE public.company_memberships "
                    "SET expires_at = NOW() - INTERVAL '1 minute' "
                    "WHERE user_id = :uid"
                ),
                {"uid": tech_info["user_id"]},
            )
        cache_service.delete("principal", str(tech_info["user_id"]))
        assert client.get("/api/auth/me", headers=tech_headers).status_code == 401
        assert (
            client.post(
                "/api/auth/change-password",
                headers=tech_headers,
                json={"current_password": tech_pw, "new_password": "NewPassword123!"},
            ).status_code
            == 401
        )
        assert client.get("/api/admin/dashboard", headers=tech_headers).status_code == 401
        assert (
            client.get("/api/admin/maintenance/requests", headers=tech_headers).status_code == 401
        )
        expired_login = client.post(
            "/api/auth/login",
            headers={"X-Auth-Realm": "tenant", "X-Company-Slug": "kuro-group"},
            json={"email": tech_email, "password": tech_pw},
        )
        assert expired_login.status_code == 401, expired_login.text
        assert "expired or been revoked" in expired_login.json()["detail"].lower()

        # Re-extend expiry so we can test explicit technician revocation
        reactivated = client.patch(
            f"/api/admin/maintenance/technicians/{tech_info['user_id']}/expiry",
            headers=owner_headers,
            json={"ttl_days": 3},
        )
        assert reactivated.status_code == 200, reactivated.text
        assert reactivated.json()["status"] == "active"

        # Existing JWT works again once reactivated (or fresh login works)
        relogin = client.post(
            "/api/auth/login",
            headers={"X-Auth-Realm": "tenant", "X-Company-Slug": "kuro-group"},
            json={"email": tech_email, "password": tech_pw},
        )
        assert relogin.status_code == 200, relogin.text
        fresh_headers = {
            "Authorization": f"Bearer {relogin.json()['access_token']}",
            "X-Company-Slug": "kuro-group",
        }

        # 6b. Revoking tech account blocks existing JWT on ALL routes (401) AND fresh login (401)
        rev_tech = client.post(
            f"/api/admin/maintenance/technicians/{tech_info['user_id']}/revoke",
            headers=owner_headers,
        )
        assert rev_tech.status_code == 200, rev_tech.text
        assert rev_tech.json()["status"] == "revoked"
        assert rev_tech.json()["is_revoked"] is True

        assert client.get("/api/auth/me", headers=fresh_headers).status_code == 401
        assert (
            client.post(
                "/api/auth/change-password",
                headers=fresh_headers,
                json={"current_password": tech_pw, "new_password": "NewPassword123!"},
            ).status_code
            == 401
        )
        assert client.get("/api/admin/dashboard", headers=fresh_headers).status_code == 401
        revoked_login = client.post(
            "/api/auth/login",
            headers={"X-Auth-Realm": "tenant", "X-Company-Slug": "kuro-group"},
            json={"email": tech_email, "password": tech_pw},
        )
        assert revoked_login.status_code == 401, revoked_login.text
        assert "expired or been revoked" in revoked_login.json()["detail"].lower()
    finally:
        _cleanup_tech_user(tech_email)
        _cleanup_tech_user(other_tech_email)


def test_team_api_blocks_maintenance_tech_and_shortening_expiry_clamps_grants(
    client: TestClient,
) -> None:
    owner_headers = _owner_headers(client)
    suffix = uuid4().hex[:8]
    tech_email = f"tech-clamp-{suffix}@kuro.dev"
    blocked_invite_email = f"tech-team-{suffix}@kuro.dev"
    tech_pw = "MaintPass123!"

    try:
        # 1. /api/admin/team must reject provisioning maintenance_tech
        team_invite = client.post(
            "/api/admin/team",
            headers=owner_headers,
            json={
                "email": blocked_invite_email,
                "full_name": "Should Fail",
                "password": tech_pw,
                "role": "maintenance_tech",
            },
        )
        assert team_invite.status_code == 422, team_invite.text

        # 2. Provision technician via maintenance API with 10-day TTL
        created = client.post(
            "/api/admin/maintenance/technicians",
            headers=owner_headers,
            json={
                "email": tech_email,
                "full_name": "Clamp Tech",
                "password": tech_pw,
                "ttl_days": 10,
            },
        )
        assert created.status_code == 201, created.text
        tech_id = created.json()["user_id"]

        # /api/admin/team must reject promoting or deleting a temp maintenance technician
        promote = client.patch(
            f"/api/admin/team/{tech_id}",
            headers=owner_headers,
            json={"role": "company_owner"},
        )
        assert promote.status_code == 422, promote.text

        remove_via_team = client.delete(
            f"/api/admin/team/{tech_id}",
            headers=owner_headers,
        )
        assert remove_via_team.status_code == 422, remove_via_team.text

        # 3. Tech requests 168h (7 days) grant; owner approves
        tech_token = login_as(client, tech_email, tech_pw)
        tech_headers = {"Authorization": f"Bearer {tech_token}", "X-Company-Slug": "kuro-group"}

        req = client.post(
            "/api/admin/maintenance/requests",
            headers=tech_headers,
            json={
                "module_code": "commerce",
                "reason": "Long trace window",
                "requested_duration_hours": 168,
            },
        )
        assert req.status_code == 201, req.text
        req_id = req.json()["id"]

        approved = client.post(
            f"/api/admin/maintenance/requests/{req_id}/approve",
            headers=owner_headers,
            json={"duration_hours": 168},
        )
        assert approved.status_code == 200, approved.text
        orig_grant_exp = datetime.fromisoformat(approved.json()["expires_at"])

        # 4a. Shorten technician TTL to 2 days -> existing grant expires_at MUST be clamped
        shortened = client.patch(
            f"/api/admin/maintenance/technicians/{tech_id}/expiry",
            headers=owner_headers,
            json={"ttl_days": 2},
        )
        assert shortened.status_code == 200, shortened.text
        short_tech_exp = datetime.fromisoformat(shortened.json()["expires_at"])

        reqs_after_patch = client.get("/api/admin/maintenance/requests", headers=owner_headers)
        assert reqs_after_patch.status_code == 200
        clamped_row = next(r for r in reqs_after_patch.json() if r["id"] == req_id)
        clamped_exp_1 = datetime.fromisoformat(clamped_row["expires_at"])
        assert clamped_exp_1 < orig_grant_exp
        assert clamped_exp_1 <= short_tech_exp + timedelta(seconds=1)

        # 4b. Re-provisioning existing technician with 1-day TTL clamps grant even further
        reprov = client.post(
            "/api/admin/maintenance/technicians",
            headers=owner_headers,
            json={
                "email": tech_email,
                "full_name": "Clamp Tech Reprov",
                "password": tech_pw,
                "ttl_days": 1,
            },
        )
        assert reprov.status_code == 201, reprov.text
        reprov_tech_exp = datetime.fromisoformat(reprov.json()["expires_at"])

        reqs_after_reprov = client.get("/api/admin/maintenance/requests", headers=owner_headers)
        assert reqs_after_reprov.status_code == 200
        clamped_row_2 = next(r for r in reqs_after_reprov.json() if r["id"] == req_id)
        clamped_exp_2 = datetime.fromisoformat(clamped_row_2["expires_at"])
        assert clamped_exp_2 < clamped_exp_1
        assert clamped_exp_2 <= reprov_tech_exp + timedelta(seconds=1)
    finally:
        _cleanup_tech_user(tech_email)
        _cleanup_tech_user(blocked_invite_email)


def test_maintenance_tech_mutating_endpoints_blocked_audit_trace_excludes_requests_and_ws_eviction(
    client: TestClient,
) -> None:
    owner_headers = _owner_headers(client)
    seller_token = login_as(client, "seller@kuro.dev")
    seller_headers = {"Authorization": f"Bearer {seller_token}", "X-Company-Slug": "kuro-group"}

    suffix = uuid4().hex[:8]
    tech_email = f"tech-sec-{suffix}@kuro.dev"
    tech_pw = "MaintPass123!"

    try:
        created = client.post(
            "/api/admin/maintenance/technicians",
            headers=owner_headers,
            json={
                "email": tech_email,
                "full_name": "Security Hardening Tech",
                "password": tech_pw,
                "ttl_days": 2,
            },
        )
        assert created.status_code == 201, created.text
        tech_id = created.json()["user_id"]

        tech_token = login_as(client, tech_email, tech_pw)
        tech_headers = {"Authorization": f"Bearer {tech_token}", "X-Company-Slug": "kuro-group"}

        # 1. MAINTENANCE_TECH is strictly blocked from mutating DASHBOARD_VIEW endpoints
        assert client.post("/api/admin/jobs/process", headers=tech_headers).status_code == 403
        notif_read_resp = client.post("/api/admin/notifications/read-all", headers=tech_headers)
        assert notif_read_resp.status_code == 403, notif_read_resp.text
        assert "read-only" in notif_read_resp.json()["detail"].lower()

        # Non-maintenance staff (e.g. seller with JOBS_IMPORT) can still trigger jobs/process
        assert client.post("/api/admin/jobs/process", headers=seller_headers).status_code == 200

        # 2. Audit trace grant must NOT expose maintenance_access_requests table
        req_resp = client.post(
            "/api/admin/maintenance/requests",
            headers=tech_headers,
            json={"module_code": "audit", "reason": "Inspect audit logs and outbox"},
        )
        assert req_resp.status_code == 201, req_resp.text
        req_id = req_resp.json()["id"]

        approve_resp = client.post(
            f"/api/admin/maintenance/requests/{req_id}/approve",
            headers=owner_headers,
            json={"review_note": "Approved audit trace"},
        )
        assert approve_resp.status_code == 200, approve_resp.text

        audit_trace = client.get("/api/admin/maintenance/trace/audit/data", headers=tech_headers)
        assert audit_trace.status_code == 200, audit_trace.text
        audit_table_names = {t["table_name"] for t in audit_trace.json()["tables"]}
        assert "audit_logs" in audit_table_names
        assert "maintenance_access_requests" not in audit_table_names

        # 3. Revoking technician immediately evicts their live WebSocket with code 4401
        notification_hub.reset()
        with client.websocket_connect(f"/api/ws/tenant/kuro-group?token={tech_token}") as tech_ws:
            initial = tech_ws.receive_json()
            assert initial["type"] == "connected"
            assert initial["channel"] == "tenant:kuro-group"

            revoke_resp = client.post(
                f"/api/admin/maintenance/technicians/{tech_id}/revoke",
                headers=owner_headers,
            )
            assert revoke_resp.status_code == 200, revoke_resp.text

            with pytest.raises(WebSocketDisconnect) as disconnect_exc:
                tech_ws.receive_json()
            assert disconnect_exc.value.code == 4401

        # 3b. Expired live WS is closed with 4401 on broadcast and on ping receive
        reactivated_ws = client.patch(
            f"/api/admin/maintenance/technicians/{tech_id}/expiry",
            headers=owner_headers,
            json={"ttl_days": 2},
        )
        assert reactivated_ws.status_code == 200, reactivated_ws.text
        fresh_ws_token = login_as(client, tech_email, tech_pw)

        with client.websocket_connect(
            f"/api/ws/tenant/kuro-group?token={fresh_ws_token}"
        ) as exp_ws_broadcast:
            assert exp_ws_broadcast.receive_json()["type"] == "connected"
            notification_hub.update_user_expiry(tech_id, datetime.now(UTC) - timedelta(seconds=5))
            notification_hub.publish_tenant("kuro-group", "expiry.probe", "Probe", "Trigger prune")
            with pytest.raises(WebSocketDisconnect) as exp_b_exc:
                exp_ws_broadcast.receive_json()
            assert exp_b_exc.value.code == 4401

        with client.websocket_connect(
            f"/api/ws/tenant/kuro-group?token={fresh_ws_token}"
        ) as exp_ws_ping:
            assert exp_ws_ping.receive_json()["type"] == "connected"
            notification_hub.update_user_expiry(tech_id, datetime.now(UTC) - timedelta(seconds=5))
            exp_ws_ping.send_json({"type": "ping"})
            with pytest.raises(WebSocketDisconnect) as exp_p_exc:
                exp_ws_ping.receive_json()
            assert exp_p_exc.value.code == 4401

        # 4. Defense-in-depth: has_active_grant() returns None when membership is expired
        reactivated = client.patch(
            f"/api/admin/maintenance/technicians/{tech_id}/expiry",
            headers=owner_headers,
            json={"ttl_days": 2},
        )
        assert reactivated.status_code == 200, reactivated.text
        tech_token_2 = login_as(client, tech_email, tech_pw)
        tech_headers_2 = {
            "Authorization": f"Bearer {tech_token_2}",
            "X-Company-Slug": "kuro-group",
        }
        req2 = client.post(
            "/api/admin/maintenance/requests",
            headers=tech_headers_2,
            json={"module_code": "commerce", "reason": "Verify membership expiry check"},
        )
        assert req2.status_code == 201, req2.text
        app2 = client.post(
            f"/api/admin/maintenance/requests/{req2.json()['id']}/approve",
            headers=owner_headers,
            json={},
        )
        assert app2.status_code == 200, app2.text

        ctx = _kuro_ctx()
        repo = SqlAlchemyMaintenanceRepository()
        from uuid import UUID

        assert repo.has_active_grant(ctx, UUID(tech_id), "commerce") is not None
        with control_session() as conn:
            conn.execute(
                text(
                    "UPDATE public.company_memberships "
                    "SET expires_at = NOW() - INTERVAL '5 minutes' "
                    "WHERE user_id = :uid AND company_id = :cid"
                ),
                {"uid": UUID(tech_id), "cid": ctx.company_id},
            )
        assert repo.has_active_grant(ctx, UUID(tech_id), "commerce") is None
    finally:
        _cleanup_tech_user(tech_email)
