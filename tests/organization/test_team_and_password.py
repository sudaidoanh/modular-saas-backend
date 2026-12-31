from __future__ import annotations

from typing import Any
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import text

from app.main import app
from app.platform.companies.infrastructure.repository import SqlAlchemyCompanyRepository
from app.shared_kernel.infrastructure.cache.cache_service import cache_service
from app.shared_kernel.infrastructure.db.session import company_session, control_session
from app.shared_kernel.infrastructure.realtime.dynamic_outbox_queue import dynamic_outbox_queue
from app.shared_kernel.presentation.dependencies import get_mail_adapter
from tests.conftest import login_as


def _cleanup_user_by_email(email: str) -> None:
    deleted_ids: list[str] = []
    with control_session() as conn:
        rows = conn.execute(
            text("DELETE FROM public.users WHERE lower(email) = lower(:email) RETURNING id"),
            {"email": email},
        ).all()
        deleted_ids = [str(r[0]) for r in rows]
    for uid in deleted_ids:
        cache_service.delete("principal", uid)


def test_team_invite_list_password_change_update_guards_and_revoke(client: TestClient) -> None:
    owner_token = login_as(client, "owner@kuro.dev")
    owner_headers = {"Authorization": f"Bearer {owner_token}", "X-Company-Slug": "kuro-group"}

    owner_me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {owner_token}"})
    assert owner_me.status_code == 200, owner_me.text
    owner_id = owner_me.json()["id"]

    # Fetch HQ branch for kuro-group
    branches_resp = client.get("/api/admin/branches", headers=owner_headers)
    assert branches_resp.status_code == 200, branches_resp.text
    branches = branches_resp.json()
    hq_branch = next(b for b in branches if b["is_headquarters"])
    hq_branch_id = hq_branch["id"]
    hq_branch_name = hq_branch["name"]

    # Non-owner (seller) lacks team:manage permission -> 403
    seller_token = login_as(client, "seller@kuro.dev")
    seller_headers = {"Authorization": f"Bearer {seller_token}", "X-Company-Slug": "kuro-group"}
    assert client.get("/api/admin/team", headers=seller_headers).status_code == 403

    unique_email = f"team-{uuid4().hex[:10]}@kuro.dev"
    initial_password = "TempPassword123!"
    updated_password = "NewSecurePassword456!"

    try:
        # 1. Validation guards on invite
        bad_role = client.post(
            "/api/admin/team",
            headers=owner_headers,
            json={
                "email": unique_email,
                "full_name": "Invalid Platform Escalation",
                "password": initial_password,
                "role": "platform_admin",
            },
        )
        assert bad_role.status_code == 422, bad_role.text

        bad_branch = client.post(
            "/api/admin/team",
            headers=owner_headers,
            json={
                "email": unique_email,
                "full_name": "Unknown Branch User",
                "password": initial_password,
                "role": "seller",
                "branch_id": str(uuid4()),
            },
        )
        assert bad_branch.status_code == 422, bad_branch.text

        # Invite brand-new unique user as seller scoped to HQ branch -> 201
        invited = client.post(
            "/api/admin/team",
            headers=owner_headers,
            json={
                "email": unique_email,
                "full_name": "Kuro Invited Seller",
                "password": initial_password,
                "role": "seller",
                "branch_id": hq_branch_id,
            },
        )
        assert invited.status_code == 201, invited.text
        member = invited.json()
        invited_user_id = member["user_id"]
        assert member["email"] == unique_email
        assert member["full_name"] == "Kuro Invited Seller"
        assert member["role"] == "seller"
        assert member["branch_id"] == hq_branch_id
        assert member["branch_name"] == hq_branch_name
        assert member["is_active"] is True

        # Duplicate invite in the same company -> 409
        duplicate = client.post(
            "/api/admin/team",
            headers=owner_headers,
            json={
                "email": unique_email,
                "full_name": "Kuro Invited Seller",
                "password": initial_password,
                "role": "seller",
            },
        )
        assert duplicate.status_code == 409, duplicate.text

        # Appears in GET /api/admin/team with branch_name
        team_list = client.get("/api/admin/team", headers=owner_headers)
        assert team_list.status_code == 200, team_list.text
        listed = next((m for m in team_list.json() if m["user_id"] == invited_user_id), None)
        assert listed is not None
        assert listed["email"] == unique_email
        assert listed["role"] == "seller"
        assert listed["branch_id"] == hq_branch_id
        assert listed["branch_name"] == hq_branch_name
        assert listed["is_active"] is True

        # Invited user can login and memberships["kuro-group"]["branch_id"] equals HQ branch id
        login_resp = client.post(
            "/api/auth/login",
            json={"email": unique_email, "password": initial_password},
        )
        assert login_resp.status_code == 200, login_resp.text
        login_data = login_resp.json()
        assert login_data["user"]["memberships"]["kuro-group"]["role"] == "seller"
        assert login_data["user"]["memberships"]["kuro-group"]["branch_id"] == hq_branch_id
        invited_token = login_data["access_token"]
        invited_auth = {"Authorization": f"Bearer {invited_token}"}
        invited_company_headers = {
            "Authorization": f"Bearer {invited_token}",
            "X-Company-Slug": "kuro-group",
        }

        # Before revocation, invited_token accesses dashboard & orders
        assert (
            client.get("/api/admin/dashboard", headers=invited_company_headers).status_code == 200
        )
        assert client.get("/api/admin/orders", headers=invited_company_headers).status_code == 200

        # 2. Change password: wrong current password -> 401
        wrong_pw = client.post(
            "/api/auth/change-password",
            headers=invited_auth,
            json={"current_password": "WrongPassword999!", "new_password": updated_password},
        )
        assert wrong_pw.status_code == 401, wrong_pw.text

        # Change password: correct current password -> 200
        ok_pw = client.post(
            "/api/auth/change-password",
            headers=invited_auth,
            json={"current_password": initial_password, "new_password": updated_password},
        )
        assert ok_pw.status_code == 200, ok_pw.text
        assert ok_pw.json() == {"status": "password_updated"}

        # Old password rejected, new password succeeds
        old_login = client.post(
            "/api/auth/login",
            json={"email": unique_email, "password": initial_password},
        )
        assert old_login.status_code == 401

        new_login = client.post(
            "/api/auth/login",
            json={"email": unique_email, "password": updated_password},
        )
        assert new_login.status_code == 200, new_login.text

        # 3. Owner updates invited user's role to branch_manager -> 200
        patched = client.patch(
            f"/api/admin/team/{invited_user_id}",
            headers=owner_headers,
            json={"role": "branch_manager"},
        )
        assert patched.status_code == 200, patched.text
        patched_body = patched.json()
        assert patched_body["user_id"] == invited_user_id
        assert patched_body["role"] == "branch_manager"
        assert patched_body["branch_id"] == hq_branch_id
        assert patched_body["branch_name"] == hq_branch_name

        # Clear branch scope -> company-wide (branch_id=None, branch_name=None)
        cleared = client.patch(
            f"/api/admin/team/{invited_user_id}",
            headers=owner_headers,
            json={"clear_branch_scope": True},
        )
        assert cleared.status_code == 200, cleared.text
        assert cleared.json()["branch_id"] is None
        assert cleared.json()["branch_name"] is None

        # Live scope & role refresh on ALREADY-ISSUED invited_token (without re-login)
        live_me = client.get("/api/auth/me", headers=invited_auth)
        assert live_me.status_code == 200, live_me.text
        assert live_me.json()["memberships"]["kuro-group"]["role"] == "branch_manager"
        assert live_me.json()["memberships"]["kuro-group"]["branch_id"] is None

        # Unknown member PATCH / DELETE -> 404
        missing_uid = str(uuid4())
        assert (
            client.patch(
                f"/api/admin/team/{missing_uid}",
                headers=owner_headers,
                json={"role": "seller"},
            ).status_code
            == 404
        )
        assert (
            client.delete(f"/api/admin/team/{missing_uid}", headers=owner_headers).status_code
            == 404
        )

        # 4. Self-demotion and self-deletion guards -> 422
        self_demote = client.patch(
            f"/api/admin/team/{owner_id}",
            headers=owner_headers,
            json={"role": "seller"},
        )
        assert self_demote.status_code == 422, self_demote.text

        self_delete = client.delete(f"/api/admin/team/{owner_id}", headers=owner_headers)
        assert self_delete.status_code == 422, self_delete.text

        # 5. Owner revokes invited user -> 204
        revoked = client.delete(f"/api/admin/team/{invited_user_id}", headers=owner_headers)
        assert revoked.status_code == 204, revoked.text

        # Instant JWT revocation: reusing already-issued invited_token IMMEDIATELY gets 403
        assert (
            client.get("/api/admin/dashboard", headers=invited_company_headers).status_code == 403
        )
        assert client.get("/api/admin/orders", headers=invited_company_headers).status_code == 403

        # Membership removed from team list and login claims
        after_team = client.get("/api/admin/team", headers=owner_headers)
        assert after_team.status_code == 200
        assert all(m["user_id"] != invited_user_id for m in after_team.json())

        post_revoke_login = client.post(
            "/api/auth/login",
            json={"email": unique_email, "password": updated_password},
        )
        assert post_revoke_login.status_code == 200
        assert "kuro-group" not in post_revoke_login.json()["user"]["memberships"]

        # Deleted user account -> already-issued JWT immediately gets 401
        _cleanup_user_by_email(unique_email)
        assert client.get("/api/auth/me", headers=invited_auth).status_code == 401
    finally:
        _cleanup_user_by_email(unique_email)


def test_team_welcome_email_branch_reassignment_and_edge_validations(client: TestClient) -> None:
    sent_emails: list[dict[str, Any]] = []

    class _SpyMailAdapter:
        def send_email(
            self,
            to_email: str,
            subject: str,
            body_text: str,
            html_body: str | None = None,
        ) -> dict[str, Any]:
            record = {
                "to_email": to_email,
                "subject": subject,
                "body_text": body_text,
                "html_body": html_body,
            }
            sent_emails.append(record)
            return {"delivered": True, "to": to_email, "subject": subject}

    # Unauthenticated change-password -> 401
    assert (
        client.post(
            "/api/auth/change-password",
            json={"current_password": "DemoPass123!", "new_password": "NewPassword123!"},
        ).status_code
        == 401
    )

    owner_token = login_as(client, "owner@kuro.dev")
    owner_headers = {"Authorization": f"Bearer {owner_token}", "X-Company-Slug": "kuro-group"}

    # Short new_password rejected by Pydantic -> 422
    assert (
        client.post(
            "/api/auth/change-password",
            headers={"Authorization": f"Bearer {owner_token}"},
            json={"current_password": "DemoPass123!", "new_password": "short"},
        ).status_code
        == 422
    )

    # Platform admin is strictly isolated from tenant workspaces -> 403
    platform_token = login_as(client, "platform@nexus.dev")
    assert (
        client.get(
            "/api/admin/team",
            headers={"Authorization": f"Bearer {platform_token}", "X-Company-Slug": "kuro-group"},
        ).status_code
        == 403
    )

    branches = client.get("/api/admin/branches", headers=owner_headers).json()
    assert len(branches) >= 2
    branch_a, branch_b = branches[0], branches[1]

    unique_email = f"team-mail-{uuid4().hex[:10]}@kuro.dev"
    created_user_id: str | None = None
    dynamic_outbox_queue.pause_auto_dispatch()
    dynamic_outbox_queue.wait_until_idle(timeout=5.0)
    app.dependency_overrides[get_mail_adapter] = _SpyMailAdapter
    try:
        invited = client.post(
            "/api/admin/team",
            headers=owner_headers,
            json={
                "email": unique_email,
                "full_name": "Branch Switcher",
                "password": "InitPassword123!",
                "role": "accountant",
                "branch_id": branch_a["id"],
            },
        )
        assert invited.status_code == 201, invited.text
        user_id = invited.json()["user_id"]
        created_user_id = user_id

        # No duplicate synchronous SMTP send during HTTP invite request; queued via outbox
        assert len(sent_emails) == 0

        # Relay outbox delivers the single queued welcome email
        relay_resp = client.post("/api/admin/audit/outbox/relay", headers=owner_headers)
        assert relay_resp.status_code == 200, relay_resp.text
        matching = [e for e in sent_emails if e["to_email"] == unique_email]
        assert len(matching) == 1
        assert "Kuro Retail Group" in matching[0]["subject"]

        # Reassign to branch_b -> 200 with updated branch_name
        reassigned = client.patch(
            f"/api/admin/team/{user_id}",
            headers=owner_headers,
            json={"branch_id": branch_b["id"]},
        )
        assert reassigned.status_code == 200, reassigned.text
        assert reassigned.json()["branch_id"] == branch_b["id"]
        assert reassigned.json()["branch_name"] == branch_b["name"]

        # Invalid PATCH payloads -> 422
        assert (
            client.patch(
                f"/api/admin/team/{user_id}",
                headers=owner_headers,
                json={"role": "platform_admin"},
            ).status_code
            == 422
        )
        assert (
            client.patch(
                f"/api/admin/team/{user_id}",
                headers=owner_headers,
                json={"branch_id": str(uuid4())},
            ).status_code
            == 422
        )
        assert (
            client.patch(
                f"/api/admin/team/{user_id}",
                headers=owner_headers,
                json={"branch_id": branch_a["id"], "clear_branch_scope": True},
            ).status_code
            == 422
        )
    finally:
        app.dependency_overrides.pop(get_mail_adapter, None)
        dynamic_outbox_queue.resume_auto_dispatch()
        if created_user_id:
            ctx = SqlAlchemyCompanyRepository().get_active_company_by_slug("kuro-group")
            with company_session(ctx) as conn:
                conn.execute(
                    text("DELETE FROM outbox_events WHERE aggregate_id = :uid"),
                    {"uid": created_user_id},
                )
                conn.execute(
                    text("DELETE FROM audit_logs WHERE resource_id = :uid"),
                    {"uid": created_user_id},
                )
        _cleanup_user_by_email(unique_email)


def test_invite_blocks_cross_tenant_and_platform_admin_linking(client: TestClient) -> None:
    owner_token = login_as(client, "owner@kuro.dev")
    owner_headers = {"Authorization": f"Bearer {owner_token}", "X-Company-Slug": "kuro-group"}

    try:
        # 1. Existing member of this same company -> 409 with company-specific message
        same_company = client.post(
            "/api/admin/team",
            headers=owner_headers,
            json={
                "email": "seller@kuro.dev",
                "full_name": "Duplicate Attempt",
                "password": "SomePassword123!",
                "role": "seller",
            },
        )
        assert same_company.status_code == 409, same_company.text
        assert same_company.json()["detail"] == "User is already a member of this company"

        # 2. Foreign company user (owner@volt.dev) -> 409, no silent linking, no full_name leak
        foreign_resp = client.post(
            "/api/admin/team",
            headers=owner_headers,
            json={
                "email": "owner@volt.dev",
                "full_name": "Attempted Link",
                "password": "SomePassword123!",
                "role": "seller",
            },
        )
        assert foreign_resp.status_code == 409, foreign_resp.text
        assert foreign_resp.json()["detail"] == "Email is already registered to an existing account"
        assert "Khoa Vo" not in foreign_resp.text

        # 3. Platform admin (platform@nexus.dev) -> 409, no silent linking, no full_name leak
        platform_resp = client.post(
            "/api/admin/team",
            headers=owner_headers,
            json={
                "email": "platform@nexus.dev",
                "full_name": "Attempted Admin Link",
                "password": "SomePassword123!",
                "role": "seller",
            },
        )
        assert platform_resp.status_code == 409, platform_resp.text
        assert (
            platform_resp.json()["detail"]
            == "Platform administrator accounts cannot be added to tenant workspaces"
        )
        assert "Doanh Su" not in platform_resp.text

        # Confirm neither foreign user nor platform admin was added to kuro-group team
        team_emails = {
            m["email"] for m in client.get("/api/admin/team", headers=owner_headers).json()
        }
        assert "owner@volt.dev" not in team_emails
        assert "platform@nexus.dev" not in team_emails
    finally:
        with control_session() as conn:
            conn.execute(
                text(
                    "DELETE FROM public.company_memberships m "
                    "USING public.users u, public.companies c "
                    "WHERE m.user_id = u.id AND m.company_id = c.id "
                    "AND c.slug = 'kuro-group' "
                    "AND lower(u.email) IN ('owner@volt.dev', 'platform@nexus.dev')"
                )
            )
