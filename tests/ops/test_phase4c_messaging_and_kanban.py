from __future__ import annotations

from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from sqlalchemy import text

from app.platform.companies.infrastructure.repository import SqlAlchemyCompanyRepository
from app.shared_kernel.infrastructure.db.session import (
    admin_transaction,
    company_session,
)
from tests.conftest import login_as


def _headers(token: str, slug: str | None = None) -> dict[str, str]:
    hdrs = {"Authorization": f"Bearer {token}"}
    if slug is not None:
        hdrs["X-Company-Slug"] = slug
    return hdrs


def _dm_room_key(uid_a: str, uid_b: str) -> str:
    low, high = (uid_a, uid_b) if uid_a <= uid_b else (uid_b, uid_a)
    return f"dm:{low}:{high}"


def test_tenant_internal_messaging_isolation_and_maintenance_tech_gating(
    client: TestClient,
) -> None:
    kuro_owner_token = login_as(client, "owner@kuro.dev")
    kuro_seller_token = login_as(client, "seller@kuro.dev")
    kuro_acct_token = login_as(client, "accountant@kuro.dev")
    volt_owner_token = login_as(client, "owner@volt.dev")
    platform_token = login_as(client, "platform@nexus.dev")

    kuro_owner_h = _headers(kuro_owner_token, "kuro-group")
    kuro_seller_h = _headers(kuro_seller_token, "kuro-group")
    kuro_acct_h = _headers(kuro_acct_token, "kuro-group")
    volt_owner_h = _headers(volt_owner_token, "volt-labs")
    plat_as_kuro_h = _headers(platform_token, "kuro-group")

    marker = uuid4().hex[:8]
    created_msg_ids: list[str] = []
    tech_email = f"msg-tech-{marker}@kuro.dev"
    tech_user_id: str | None = None

    try:
        # Platform admin is strictly isolated from tenant messaging endpoints
        assert client.get("/api/admin/messages/contacts", headers=plat_as_kuro_h).status_code == 403
        assert client.get("/api/admin/messages", headers=plat_as_kuro_h).status_code == 403
        assert (
            client.post(
                "/api/admin/messages",
                headers=plat_as_kuro_h,
                json={"body": "platform intrusion", "room_key": "general"},
            ).status_code
            == 403
        )

        # Contacts list returns only active kuro-group members
        contacts_resp = client.get("/api/admin/messages/contacts", headers=kuro_owner_h)
        assert contacts_resp.status_code == 200, contacts_resp.text
        contacts = contacts_resp.json()
        by_email = {c["email"]: c for c in contacts}
        assert "owner@kuro.dev" in by_email
        assert "seller@kuro.dev" in by_email
        assert "accountant@kuro.dev" in by_email
        assert "owner@volt.dev" not in by_email
        assert "platform@nexus.dev" not in by_email
        assert "ops@nexus.dev" not in by_email

        owner_uid = by_email["owner@kuro.dev"]["user_id"]
        seller_uid = by_email["seller@kuro.dev"]["user_id"]

        # Look up foreign user IDs to verify cross-tenant / cross-realm DM rejection
        volt_contacts = client.get("/api/admin/messages/contacts", headers=volt_owner_h).json()
        volt_owner_uid = next(c["user_id"] for c in volt_contacts if c["email"] == "owner@volt.dev")
        plat_contacts = client.get(
            "/api/platform/messages/contacts", headers=_headers(platform_token)
        ).json()
        plat_uid = next(c["user_id"] for c in plat_contacts if c["email"] == "platform@nexus.dev")

        # Cross-tenant & cross-realm DM attempts must fail (403 or 404)
        bad_volt = client.post(
            "/api/admin/messages",
            headers=kuro_owner_h,
            json={"recipient_user_id": volt_owner_uid, "body": f"cross-tenant-{marker}"},
        )
        assert bad_volt.status_code in {403, 404}, bad_volt.text

        bad_plat = client.post(
            "/api/admin/messages",
            headers=kuro_owner_h,
            json={"recipient_user_id": plat_uid, "body": f"cross-realm-{marker}"},
        )
        assert bad_plat.status_code in {403, 404}, bad_plat.text

        # Owner sends DM to seller + team-wide general message
        dm_body = f"Private DM owner->seller {marker}"
        gen_body = f"General broadcast {marker}"

        dm_resp = client.post(
            "/api/admin/messages",
            headers=kuro_owner_h,
            json={"recipient_user_id": seller_uid, "body": dm_body},
        )
        assert dm_resp.status_code == 201, dm_resp.text
        dm_msg = dm_resp.json()
        created_msg_ids.append(dm_msg["id"])
        expected_dm_room = _dm_room_key(owner_uid, seller_uid)
        assert dm_msg["room_key"] == expected_dm_room
        assert dm_msg["recipient_user_id"] == seller_uid

        gen_resp = client.post(
            "/api/admin/messages",
            headers=kuro_owner_h,
            json={"room_key": "general", "body": gen_body},
        )
        assert gen_resp.status_code == 201, gen_resp.text
        gen_msg = gen_resp.json()
        created_msg_ids.append(gen_msg["id"])
        assert gen_msg["room_key"] == "general"

        # Seller reads both DM (via peer_user_id) and general
        seller_dm = client.get(
            f"/api/admin/messages?peer_user_id={owner_uid}", headers=kuro_seller_h
        )
        assert seller_dm.status_code == 200, seller_dm.text
        assert int(seller_dm.headers["X-Total-Count"]) >= 1
        assert any(m["body"] == dm_body for m in seller_dm.json())

        seller_gen = client.get("/api/admin/messages?room_key=general", headers=kuro_seller_h)
        assert seller_gen.status_code == 200, seller_gen.text
        assert any(m["body"] == gen_body for m in seller_gen.json())

        # Accountant can read general, but gets 403 trying to eavesdrop on owner<->seller DM
        acct_gen = client.get("/api/admin/messages?room_key=general", headers=kuro_acct_h)
        assert acct_gen.status_code == 200, acct_gen.text
        assert any(m["body"] == gen_body for m in acct_gen.json())

        eavesdrop = client.get(
            f"/api/admin/messages?room_key={expected_dm_room}", headers=kuro_acct_h
        )
        assert eavesdrop.status_code == 403, eavesdrop.text

        spoof_post = client.post(
            "/api/admin/messages",
            headers=kuro_acct_h,
            json={"room_key": expected_dm_room, "body": "injected"},
        )
        assert spoof_post.status_code == 403, spoof_post.text

        # Volt-labs sees zero kuro-group messages in its isolated schema
        volt_gen = client.get("/api/admin/messages?room_key=general", headers=volt_owner_h)
        assert volt_gen.status_code == 200, volt_gen.text
        assert not any(marker in m["body"] for m in volt_gen.json())

        # Maintenance technician CAN use tenant internal messaging, but gets 403 on Support Tickets
        tech_create = client.post(
            "/api/admin/maintenance/technicians",
            headers=kuro_owner_h,
            json={
                "email": tech_email,
                "full_name": "Temp Msg Tech",
                "password": "TechPass123!",
                "ttl_days": 2,
            },
        )
        assert tech_create.status_code == 201, tech_create.text
        tech_user_id = tech_create.json()["user_id"]

        tech_token = login_as(client, tech_email, password="TechPass123!")
        tech_h = _headers(tech_token, "kuro-group")

        tech_dm = client.post(
            "/api/admin/messages",
            headers=tech_h,
            json={"recipient_user_id": owner_uid, "body": f"Tech ping {marker}"},
        )
        assert tech_dm.status_code == 201, tech_dm.text
        created_msg_ids.append(tech_dm.json()["id"])

        # Maintenance technician blocked from Platform Support Tickets
        assert client.get("/api/admin/support/tickets", headers=tech_h).status_code == 403
        assert (
            client.post(
                "/api/admin/support/tickets",
                headers=tech_h,
                json={"subject": "Tech should be blocked", "description": "no access"},
            ).status_code
            == 403
        )
    finally:
        if created_msg_ids:
            kuro_ctx = SqlAlchemyCompanyRepository().get_active_company_by_slug("kuro-group")
            with company_session(kuro_ctx) as conn:
                for mid in created_msg_ids:
                    conn.execute(
                        text("DELETE FROM tenant_messages WHERE id = :mid"),
                        {"mid": UUID(mid)},
                    )
        if tech_user_id:
            with admin_transaction() as conn:
                conn.execute(
                    text("DELETE FROM public.users WHERE id = :uid"),
                    {"uid": UUID(tech_user_id)},
                )


def test_platform_internal_messaging_isolation(client: TestClient) -> None:
    plat_token = login_as(client, "platform@nexus.dev")
    ops_token = login_as(client, "ops@nexus.dev")
    kuro_owner_token = login_as(client, "owner@kuro.dev")

    plat_h = _headers(plat_token)
    ops_h = _headers(ops_token)
    tenant_h = _headers(kuro_owner_token)

    marker = uuid4().hex[:8]
    created_ids: list[str] = []

    try:
        # Tenant users are strictly blocked from platform internal messaging
        assert client.get("/api/platform/messages/contacts", headers=tenant_h).status_code == 403
        assert client.get("/api/platform/messages", headers=tenant_h).status_code == 403
        assert (
            client.post(
                "/api/platform/messages",
                headers=tenant_h,
                json={"body": "tenant intrusion", "room_key": "ops-general"},
            ).status_code
            == 403
        )

        # Platform contacts lists both seeded platform operators and no tenant users
        contacts_resp = client.get("/api/platform/messages/contacts", headers=plat_h)
        assert contacts_resp.status_code == 200, contacts_resp.text
        by_email = {c["email"]: c for c in contacts_resp.json()}
        assert "platform@nexus.dev" in by_email
        assert "ops@nexus.dev" in by_email
        assert "owner@kuro.dev" not in by_email

        plat_uid = by_email["platform@nexus.dev"]["user_id"]
        ops_uid = by_email["ops@nexus.dev"]["user_id"]

        # Platform cannot DM a tenant user
        kuro_contacts = client.get(
            "/api/admin/messages/contacts",
            headers=_headers(kuro_owner_token, "kuro-group"),
        ).json()
        kuro_owner_uid = next(c["user_id"] for c in kuro_contacts if c["email"] == "owner@kuro.dev")
        bad_dm = client.post(
            "/api/platform/messages",
            headers=plat_h,
            json={"recipient_user_id": kuro_owner_uid, "body": "cross-realm"},
        )
        assert bad_dm.status_code in {403, 404}, bad_dm.text

        # platform@nexus.dev sends DM to ops@nexus.dev + ops-general message
        dm_body = f"Ops DM {marker}"
        gen_body = f"Ops general {marker}"

        dm_resp = client.post(
            "/api/platform/messages",
            headers=plat_h,
            json={"recipient_user_id": ops_uid, "body": dm_body},
        )
        assert dm_resp.status_code == 201, dm_resp.text
        created_ids.append(dm_resp.json()["id"])
        assert dm_resp.json()["room_key"] == _dm_room_key(plat_uid, ops_uid)

        gen_resp = client.post(
            "/api/platform/messages",
            headers=plat_h,
            json={"room_key": "ops-general", "body": gen_body},
        )
        assert gen_resp.status_code == 201, gen_resp.text
        created_ids.append(gen_resp.json()["id"])

        # ops@nexus.dev reads both DM and ops-general
        ops_dm = client.get(f"/api/platform/messages?peer_user_id={plat_uid}", headers=ops_h)
        assert ops_dm.status_code == 200, ops_dm.text
        assert int(ops_dm.headers["X-Total-Count"]) >= 1
        assert any(m["body"] == dm_body for m in ops_dm.json())

        ops_gen = client.get("/api/platform/messages?room_key=ops-general", headers=ops_h)
        assert ops_gen.status_code == 200, ops_gen.text
        assert any(m["body"] == gen_body for m in ops_gen.json())

        # Non-participant DM room read returns 403
        other_room = _dm_room_key(str(uuid4()), str(uuid4()))
        assert (
            client.get(f"/api/platform/messages?room_key={other_room}", headers=ops_h).status_code
            == 403
        )
    finally:
        if created_ids:
            with admin_transaction() as conn:
                for mid in created_ids:
                    conn.execute(
                        text("DELETE FROM public.platform_messages WHERE id = :mid"),
                        {"mid": UUID(mid)},
                    )


def test_support_tickets_and_platform_kanban_end_to_end(client: TestClient) -> None:
    kuro_token = login_as(client, "owner@kuro.dev")
    volt_token = login_as(client, "owner@volt.dev")
    plat_token = login_as(client, "platform@nexus.dev")

    kuro_h = _headers(kuro_token, "kuro-group")
    volt_h = _headers(volt_token, "volt-labs")
    plat_h = _headers(plat_token)

    marker = uuid4().hex[:8]
    created_ticket_id: str | None = None

    try:
        # Cross-realm RBAC checks
        assert client.get("/api/platform/support/kanban", headers=kuro_h).status_code == 403
        assert client.get("/api/platform/support/tickets", headers=kuro_h).status_code == 403
        assert (
            client.get(
                "/api/admin/support/tickets", headers=_headers(plat_token, "kuro-group")
            ).status_code
            == 403
        )

        # 1. Kuro owner creates an investigation ticket
        create_resp = client.post(
            "/api/admin/support/tickets",
            headers=kuro_h,
            json={
                "subject": f"Checkout webhook latency spike {marker}",
                "description": f"Observed 5s latency on order settlement ({marker}).",
                "category": "investigation",
                "priority": "high",
                "module_code": "commerce",
            },
        )
        assert create_resp.status_code == 201, create_resp.text
        ticket = create_resp.json()
        created_ticket_id = ticket["id"]
        assert ticket["status"] == "new"
        assert ticket["priority"] == "high"
        assert ticket["category"] == "investigation"
        assert ticket["company_slug"] == "kuro-group"
        assert ticket["version_lock"] == 1
        assert ticket["ticket_number"].startswith("TKT-")

        # Appears in Platform Kanban board under "new"
        kanban_resp = client.get("/api/platform/support/kanban", headers=plat_h)
        assert kanban_resp.status_code == 200, kanban_resp.text
        kanban = kanban_resp.json()
        assert kanban["column_counts"]["new"] >= 1
        assert any(t["id"] == created_ticket_id for t in kanban["columns"]["new"])
        ops_assignee = next(a for a in kanban["assignees"] if a["email"] == "ops@nexus.dev")

        # Platform receives support.ticket_created notification
        plat_notifs = client.get("/api/platform/notifications", headers=plat_h)
        assert plat_notifs.status_code == 200
        assert any(
            n["event_type"] == "support.ticket_created"
            and n["metadata"].get("ticket_id") == created_ticket_id
            for n in plat_notifs.json()["notifications"]
        )

        # 2. Volt owner CANNOT see or touch kuro-group's ticket (404)
        volt_list = client.get("/api/admin/support/tickets", headers=volt_h)
        assert volt_list.status_code == 200
        assert not any(t["id"] == created_ticket_id for t in volt_list.json())

        assert (
            client.get(
                f"/api/admin/support/tickets/{created_ticket_id}", headers=volt_h
            ).status_code
            == 404
        )
        assert (
            client.post(
                f"/api/admin/support/tickets/{created_ticket_id}/messages",
                headers=volt_h,
                json={"body": "unauthorized reply"},
            ).status_code
            == 404
        )

        # 3. Platform cannot assign a non-platform tenant user as assignee
        kuro_contacts = client.get("/api/admin/messages/contacts", headers=kuro_h).json()
        kuro_owner_uid = next(c["user_id"] for c in kuro_contacts if c["email"] == "owner@kuro.dev")
        bad_assign = client.patch(
            f"/api/platform/support/tickets/{created_ticket_id}",
            headers=plat_h,
            json={"assignee_user_id": kuro_owner_uid, "version_lock": 1},
        )
        assert bad_assign.status_code in {404, 422}, bad_assign.text

        # 4. Platform moves ticket new -> investigating and assigns ops@nexus.dev
        move1 = client.patch(
            f"/api/platform/support/tickets/{created_ticket_id}",
            headers=plat_h,
            json={
                "status": "investigating",
                "assignee_user_id": ops_assignee["user_id"],
                "version_lock": 1,
            },
        )
        assert move1.status_code == 200, move1.text
        t1 = move1.json()
        assert t1["status"] == "investigating"
        assert t1["assignee_email"] == "ops@nexus.dev"
        assert t1["version_lock"] == 2

        # Stale version_lock returns 409 Conflict
        stale = client.patch(
            f"/api/platform/support/tickets/{created_ticket_id}",
            headers=plat_h,
            json={"status": "resolved", "version_lock": 1},
        )
        assert stale.status_code == 409, stale.text

        # Move investigating -> resolved with current version_lock=2
        move2 = client.patch(
            f"/api/platform/support/tickets/{created_ticket_id}",
            headers=plat_h,
            json={
                "status": "resolved",
                "resolution_summary": "Scaled outbox relay worker pool; latency back under 120ms.",
                "version_lock": 2,
            },
        )
        assert move2.status_code == 200, move2.text
        t2 = move2.json()
        assert t2["status"] == "resolved"
        assert t2["version_lock"] == 3

        # 5. Platform replies to tenant, and tenant replies back
        plat_reply_body = f"Root cause fixed and verified ({marker})."
        plat_reply = client.post(
            f"/api/platform/support/tickets/{created_ticket_id}/messages",
            headers=plat_h,
            json={"body": plat_reply_body},
        )
        assert plat_reply.status_code == 201, plat_reply.text
        assert plat_reply.json()["sender_realm"] == "platform"

        tenant_reply_body = f"Confirmed on our side, thanks! ({marker})"
        tenant_reply = client.post(
            f"/api/admin/support/tickets/{created_ticket_id}/messages",
            headers=kuro_h,
            json={"body": tenant_reply_body},
        )
        assert tenant_reply.status_code == 201, tenant_reply.text
        assert tenant_reply.json()["sender_realm"] == "tenant"

        # 6. Kuro owner sees updated status, assignee, summary & Platform's reply
        detail_resp = client.get(f"/api/admin/support/tickets/{created_ticket_id}", headers=kuro_h)
        assert detail_resp.status_code == 200, detail_resp.text
        detail = detail_resp.json()
        assert detail["ticket"]["status"] == "resolved"
        assert detail["ticket"]["assignee_email"] == "ops@nexus.dev"
        assert "Scaled outbox" in detail["ticket"]["resolution_summary"]
        bodies = [m["body"] for m in detail["messages"]]
        assert plat_reply_body in bodies
        assert tenant_reply_body in bodies

        # 7. Kuro owner received support.ticket_updated and support.ticket_reply in notifications
        kuro_notifs = client.get("/api/admin/notifications", headers=kuro_h)
        assert kuro_notifs.status_code == 200, kuro_notifs.text
        notif_events = {
            n["event_type"]
            for n in kuro_notifs.json()["notifications"]
            if n["metadata"].get("ticket_id") == created_ticket_id
        }
        assert "support.ticket_updated" in notif_events
        assert "support.ticket_reply" in notif_events
    finally:
        if created_ticket_id:
            with admin_transaction() as conn:
                conn.execute(
                    text("DELETE FROM public.support_tickets WHERE id = :tid"),
                    {"tid": UUID(created_ticket_id)},
                )


def test_kanban_filters_unassign_and_validation_edge_cases(client: TestClient) -> None:
    kuro_token = login_as(client, "owner@kuro.dev")
    plat_token = login_as(client, "platform@nexus.dev")

    kuro_h = _headers(kuro_token, "kuro-group")
    plat_h = _headers(plat_token)

    marker = uuid4().hex[:8]
    created_ticket_id: str | None = None

    try:
        # Self-DM & malformed room_key rejected with 422
        contacts = client.get("/api/admin/messages/contacts", headers=kuro_h).json()
        owner_uid = next(c["user_id"] for c in contacts if c["email"] == "owner@kuro.dev")
        assert (
            client.post(
                "/api/admin/messages",
                headers=kuro_h,
                json={"recipient_user_id": owner_uid, "body": "talking to myself"},
            ).status_code
            == 422
        )
        assert (
            client.get(f"/api/admin/messages?peer_user_id={owner_uid}", headers=kuro_h).status_code
            == 422
        )
        assert (
            client.get("/api/admin/messages?room_key=dm:not-a-uuid", headers=kuro_h).status_code
            == 422
        )
        assert (
            client.get(
                "/api/admin/support/tickets?status=unknown_status", headers=kuro_h
            ).status_code
            == 422
        )

        # Create ticket, assign, filter via /tickets & /kanban, then unassign
        created = client.post(
            "/api/admin/support/tickets",
            headers=kuro_h,
            json={
                "subject": f"Ledger export timeout {marker}",
                "description": f"Timeout when exporting Q4 journals ({marker})",
                "category": "bug",
                "priority": "urgent",
                "module_code": "accounting",
            },
        )
        assert created.status_code == 201, created.text
        created_ticket_id = created.json()["id"]

        plat_contacts = client.get("/api/platform/messages/contacts", headers=plat_h).json()
        ops_uid = next(c["user_id"] for c in plat_contacts if c["email"] == "ops@nexus.dev")

        assigned = client.patch(
            f"/api/platform/support/tickets/{created_ticket_id}",
            headers=plat_h,
            json={"status": "triaging", "assignee_user_id": ops_uid, "version_lock": 1},
        )
        assert assigned.status_code == 200, assigned.text
        assert assigned.json()["assignee_user_id"] == ops_uid
        assert assigned.json()["version_lock"] == 2

        # Filter platform tickets list & kanban by query, priority, company_slug & assignee
        filtered_list = client.get(
            f"/api/platform/support/tickets?status=triaging&priority=urgent&company_slug=kuro-group&q={marker}",
            headers=plat_h,
        )
        assert filtered_list.status_code == 200, filtered_list.text
        assert int(filtered_list.headers["X-Total-Count"]) == 1
        assert filtered_list.json()[0]["id"] == created_ticket_id

        filtered_kanban = client.get(
            f"/api/platform/support/kanban?priority=urgent&company_slug=kuro-group&assignee_user_id={ops_uid}&q={marker}",
            headers=plat_h,
        )
        assert filtered_kanban.status_code == 200, filtered_kanban.text
        kb = filtered_kanban.json()
        assert kb["total"] == 1
        assert kb["column_counts"]["triaging"] == 1
        assert kb["columns"]["triaging"][0]["id"] == created_ticket_id

        # Platform detail endpoint returns ticket + initial message
        plat_detail = client.get(
            f"/api/platform/support/tickets/{created_ticket_id}", headers=plat_h
        )
        assert plat_detail.status_code == 200, plat_detail.text
        assert plat_detail.json()["ticket"]["id"] == created_ticket_id
        assert len(plat_detail.json()["messages"]) == 1

        # Unassign ticket (explicit null assignee_user_id)
        unassigned = client.patch(
            f"/api/platform/support/tickets/{created_ticket_id}",
            headers=plat_h,
            json={"assignee_user_id": None, "version_lock": 2},
        )
        assert unassigned.status_code == 200, unassigned.text
        assert unassigned.json()["assignee_user_id"] is None
        assert unassigned.json()["assignee_email"] is None
        assert unassigned.json()["version_lock"] == 3
    finally:
        if created_ticket_id:
            with admin_transaction() as conn:
                conn.execute(
                    text("DELETE FROM public.support_tickets WHERE id = :tid"),
                    {"tid": UUID(created_ticket_id)},
                )
