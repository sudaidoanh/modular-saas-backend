from __future__ import annotations

from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from sqlalchemy import text

from app.organization.kanban.domain.rules import can_delete_kanban_task
from app.platform.companies.infrastructure.repository import SqlAlchemyCompanyRepository
from app.shared_kernel.domain.constants import Role
from app.shared_kernel.infrastructure.db.session import company_session, control_session
from app.shared_kernel.infrastructure.realtime.ws_hub import notification_hub
from tests.conftest import login_as


def _headers(
    token: str, slug: str | None = None, extra: dict[str, str] | None = None
) -> dict[str, str]:
    hdrs = {"Authorization": f"Bearer {token}"}
    if slug is not None:
        hdrs["X-Company-Slug"] = slug
    if extra:
        hdrs.update(extra)
    return hdrs


def _cleanup_tasks(slug: str, task_ids: list[str]) -> None:
    if not task_ids:
        return
    ctx = SqlAlchemyCompanyRepository().get_active_company_by_slug(slug)
    with company_session(ctx) as conn:
        for tid in task_ids:
            conn.execute(text("DELETE FROM kanban_tasks WHERE id = :tid"), {"tid": UUID(tid)})


def _cleanup_tech_user(email: str) -> None:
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
            conn.execute(text("DELETE FROM public.users WHERE id = :uid"), {"uid": uid})


def test_kanban_board_seeded_data_and_filters(client: TestClient) -> None:
    kuro_owner_token = login_as(client, "owner@kuro.dev")
    platform_token = login_as(client, "platform@nexus.dev")
    kuro_h = _headers(kuro_owner_token, "kuro-group")
    plat_as_kuro_h = _headers(platform_token, "kuro-group")

    # Platform admin is strictly isolated from tenant kanban endpoints
    assert client.get("/api/admin/kanban/board", headers=plat_as_kuro_h).status_code == 403
    assert (
        client.post(
            "/api/admin/kanban/tasks",
            headers=plat_as_kuro_h,
            json={"title": "Platform intrusion"},
        ).status_code
        == 403
    )

    resp = client.get("/api/admin/kanban/board", headers=kuro_h)
    assert resp.status_code == 200, resp.text
    board = resp.json()

    expected_statuses = ["backlog", "todo", "in_progress", "in_review", "done", "blocked"]
    assert board["statuses"] == expected_statuses
    assert list(board["columns"].keys()) == expected_statuses
    assert list(board["column_counts"].keys()) == expected_statuses
    assert sum(board["column_counts"].values()) == board["total"]
    assert board["total"] >= 4

    # Verify assignees & branches lists
    assert len(board["assignees"]) >= 3
    assignee_by_email = {a["email"]: a for a in board["assignees"]}
    assert "owner@kuro.dev" in assignee_by_email
    assert "accountant@kuro.dev" in assignee_by_email
    assert "seller@kuro.dev" in assignee_by_email
    assert "owner@volt.dev" not in assignee_by_email
    for field in ("user_id", "email", "full_name", "role"):
        assert field in assignee_by_email["owner@kuro.dev"]

    assert len(board["branches"]) >= 1
    for field in ("id", "name", "code"):
        assert field in board["branches"][0]

    # Verify 4 seeded tasks on kuro-group
    all_tasks = [t for col in board["columns"].values() for t in col]
    by_num = {t["task_number"]: t for t in all_tasks}
    assert by_num["TSK-KURO01"]["status"] == "todo"
    assert by_num["TSK-KURO02"]["status"] == "in_progress"
    assert by_num["TSK-KURO03"]["status"] == "in_review"
    assert by_num["TSK-KURO04"]["status"] == "done"

    sample_task = by_num["TSK-KURO01"]
    for required_field in (
        "id",
        "company_id",
        "branch_id",
        "branch_name",
        "task_number",
        "title",
        "description",
        "status",
        "priority",
        "assignee_user_id",
        "assignee_name",
        "assignee_email",
        "due_date",
        "tags",
        "position",
        "comment_count",
        "version_lock",
        "created_by_email",
        "created_at",
        "updated_at",
    ):
        assert required_field in sample_task

    # Filter by q
    q_resp = client.get("/api/admin/kanban/board?q=TSK-KURO02", headers=kuro_h)
    assert q_resp.status_code == 200, q_resp.text
    q_board = q_resp.json()
    assert q_board["total"] == 1
    assert q_board["columns"]["in_progress"][0]["task_number"] == "TSK-KURO02"

    # Filter by priority
    pri_resp = client.get("/api/admin/kanban/board?priority=urgent", headers=kuro_h)
    assert pri_resp.status_code == 200, pri_resp.text
    pri_tasks = [t for col in pri_resp.json()["columns"].values() for t in col]
    assert len(pri_tasks) >= 1
    assert all(t["priority"] == "urgent" for t in pri_tasks)

    # Filter by assignee_user_id
    acct_uid = assignee_by_email["accountant@kuro.dev"]["user_id"]
    ass_resp = client.get(f"/api/admin/kanban/board?assignee_user_id={acct_uid}", headers=kuro_h)
    assert ass_resp.status_code == 200, ass_resp.text
    ass_tasks = [t for col in ass_resp.json()["columns"].values() for t in col]
    assert len(ass_tasks) >= 1
    assert all(t["assignee_user_id"] == acct_uid for t in ass_tasks)

    # Filter by branch_id
    hq_branch_id = sample_task["branch_id"]
    assert hq_branch_id is not None
    br_resp = client.get(f"/api/admin/kanban/board?branch_id={hq_branch_id}", headers=kuro_h)
    assert br_resp.status_code == 200, br_resp.text
    br_tasks = [t for col in br_resp.json()["columns"].values() for t in col]
    assert len(br_tasks) >= 1
    assert all(t["branch_id"] == hq_branch_id for t in br_tasks)

    # Invalid filter values -> 422
    assert client.get("/api/admin/kanban/board?priority=invalid", headers=kuro_h).status_code == 422
    assert (
        client.get("/api/admin/kanban/board?branch_id=not-a-uuid", headers=kuro_h).status_code
        == 422
    )
    assert (
        client.get("/api/admin/kanban/board?assignee_user_id=bad", headers=kuro_h).status_code
        == 422
    )


def test_kanban_create_idempotency_validation_and_detail_comments(client: TestClient) -> None:
    kuro_owner_token = login_as(client, "owner@kuro.dev")
    volt_owner_token = login_as(client, "owner@volt.dev")
    kuro_h = _headers(kuro_owner_token, "kuro-group")
    volt_h = _headers(volt_owner_token, "volt-labs")

    kuro_board = client.get("/api/admin/kanban/board", headers=kuro_h).json()
    volt_board = client.get("/api/admin/kanban/board", headers=volt_h).json()

    kuro_branch = kuro_board["branches"][0]
    volt_branch = volt_board["branches"][0]
    kuro_seller = next(a for a in kuro_board["assignees"] if a["email"] == "seller@kuro.dev")
    volt_owner = next(a for a in volt_board["assignees"] if a["email"] == "owner@volt.dev")

    marker = uuid4().hex[:8]
    created_ids: list[str] = []

    try:
        # Validation rejections
        assert (
            client.post(
                "/api/admin/kanban/tasks",
                headers=kuro_h,
                json={"title": "Bad date", "due_date": "2026-02-30"},
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/api/admin/kanban/tasks",
                headers=kuro_h,
                json={"title": "Bad date fmt", "due_date": "05/01/2026"},
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/api/admin/kanban/tasks",
                headers=kuro_h,
                json={"title": "Too many tags", "tags": [f"t{i}" for i in range(11)]},
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/api/admin/kanban/tasks",
                headers=kuro_h,
                json={"title": "Long tag", "tags": ["x" * 33]},
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/api/admin/kanban/tasks",
                headers=kuro_h,
                json={"title": "Bad status", "status": "archived"},
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/api/admin/kanban/tasks",
                headers=kuro_h,
                json={"title": "Bad priority", "priority": "critical"},
            ).status_code
            == 422
        )

        # Foreign branch_id & foreign assignee_user_id must fail (404)
        assert (
            client.post(
                "/api/admin/kanban/tasks",
                headers=kuro_h,
                json={"title": "Foreign branch", "branch_id": volt_branch["id"]},
            ).status_code
            == 404
        )
        assert (
            client.post(
                "/api/admin/kanban/tasks",
                headers=kuro_h,
                json={"title": "Foreign assignee", "assignee_user_id": volt_owner["user_id"]},
            ).status_code
            == 404
        )

        # Create task with Idempotency-Key
        idem_key = f"kanban-create-{marker}"
        payload = {
            "title": f"Restock Winter Anorak {marker}",
            "description": "Coordinate warehouse replenishment for flagship showroom.",
            "status": "backlog",
            "priority": "high",
            "assignee_user_id": kuro_seller["user_id"],
            "branch_id": kuro_branch["id"],
            "due_date": "2026-12-15",
            "tags": ["  retail ", "urgent-ops"],
        }
        create_resp = client.post(
            "/api/admin/kanban/tasks",
            headers=_headers(kuro_owner_token, "kuro-group", {"Idempotency-Key": idem_key}),
            json=payload,
        )
        assert create_resp.status_code == 201, create_resp.text
        task = create_resp.json()
        created_ids.append(task["id"])

        assert task["task_number"].startswith("TSK-")
        assert task["title"] == payload["title"]
        assert task["status"] == "backlog"
        assert task["priority"] == "high"
        assert task["assignee_user_id"] == kuro_seller["user_id"]
        assert task["assignee_email"] == "seller@kuro.dev"
        assert task["assignee_name"] == kuro_seller["full_name"]
        assert task["branch_id"] == kuro_branch["id"]
        assert task["branch_name"] == kuro_branch["name"]
        assert task["due_date"] == "2026-12-15"
        assert task["tags"] == ["retail", "urgent-ops"]
        assert task["version_lock"] == 1
        assert task["comment_count"] == 0
        assert task["created_by_email"] == "owner@kuro.dev"

        # Replay with identical Idempotency-Key returns same task + Idempotency-Replayed header
        replay_resp = client.post(
            "/api/admin/kanban/tasks",
            headers=_headers(kuro_owner_token, "kuro-group", {"Idempotency-Key": idem_key}),
            json=payload,
        )
        assert replay_resp.status_code == 201, replay_resp.text
        assert replay_resp.headers.get("Idempotency-Replayed") == "true"
        assert replay_resp.json()["id"] == task["id"]
        assert replay_resp.json()["task_number"] == task["task_number"]

        # Verify WS notification was published for task creation
        recent_ws = notification_hub.list_notifications("tenant:kuro-group")
        assert any(
            n["event_type"] == "kanban.task_created" and n["metadata"].get("task_id") == task["id"]
            for n in recent_ws
        )

        # Verify audit log recorded for task creation
        audit_resp = client.get(
            "/api/admin/audit/logs?action=kanban.task_created&page_size=20",
            headers=kuro_h,
        )
        assert audit_resp.status_code == 200, audit_resp.text
        assert any(log["resource_id"] == task["id"] for log in audit_resp.json())

        # Task detail before comments
        detail_resp = client.get(f"/api/admin/kanban/tasks/{task['id']}", headers=kuro_h)
        assert detail_resp.status_code == 200, detail_resp.text
        detail = detail_resp.json()
        assert detail["task"]["id"] == task["id"]
        assert detail["comments"] == []

        # Empty comment rejected
        assert (
            client.post(
                f"/api/admin/kanban/tasks/{task['id']}/comments",
                headers=kuro_h,
                json={"body": "   "},
            ).status_code
            == 422
        )

        # Add comment
        comment_resp = client.post(
            f"/api/admin/kanban/tasks/{task['id']}/comments",
            headers=kuro_h,
            json={"body": f"Confirmed shipment ETA {marker}"},
        )
        assert comment_resp.status_code == 201, comment_resp.text
        comment = comment_resp.json()
        assert comment["task_id"] == task["id"]
        assert comment["author_email"] == "owner@kuro.dev"
        assert comment["body"] == f"Confirmed shipment ETA {marker}"

        # Verify WS notification for comment
        recent_ws_after = notification_hub.list_notifications("tenant:kuro-group")
        assert any(
            n["event_type"] == "kanban.task_commented"
            and n["metadata"].get("task_id") == task["id"]
            for n in recent_ws_after
        )

        # Detail now shows comment + updated comment_count
        detail_after = client.get(f"/api/admin/kanban/tasks/{task['id']}", headers=kuro_h).json()
        assert len(detail_after["comments"]) == 1
        assert detail_after["task"]["comment_count"] == 1
    finally:
        _cleanup_tasks("kuro-group", created_ids)


def test_kanban_patch_version_lock_conflict_and_nullable_clearing(client: TestClient) -> None:
    kuro_owner_token = login_as(client, "owner@kuro.dev")
    kuro_h = _headers(kuro_owner_token, "kuro-group")

    board = client.get("/api/admin/kanban/board", headers=kuro_h).json()
    kuro_branch = board["branches"][0]
    kuro_seller = next(a for a in board["assignees"] if a["email"] == "seller@kuro.dev")

    marker = uuid4().hex[:8]
    created_ids: list[str] = []

    try:
        create_resp = client.post(
            "/api/admin/kanban/tasks",
            headers=kuro_h,
            json={
                "title": f"Drag Move Task {marker}",
                "status": "todo",
                "priority": "medium",
                "branch_id": kuro_branch["id"],
                "assignee_user_id": kuro_seller["user_id"],
                "due_date": "2026-11-30",
                "tags": ["ops"],
            },
        )
        assert create_resp.status_code == 201, create_resp.text
        task = create_resp.json()
        created_ids.append(task["id"])
        assert task["version_lock"] == 1

        # Drag-move update with valid version_lock
        patch_resp = client.patch(
            f"/api/admin/kanban/tasks/{task['id']}",
            headers=kuro_h,
            json={
                "status": "in_progress",
                "priority": "urgent",
                "position": 3,
                "title": f"Drag Move Updated {marker}",
                "version_lock": 1,
            },
        )
        assert patch_resp.status_code == 200, patch_resp.text
        updated = patch_resp.json()
        assert updated["status"] == "in_progress"
        assert updated["priority"] == "urgent"
        assert updated["position"] == 3
        assert updated["version_lock"] == 2
        # Unspecified nullable fields remain intact
        assert updated["due_date"] == "2026-11-30"
        assert updated["assignee_user_id"] == kuro_seller["user_id"]
        assert updated["branch_id"] == kuro_branch["id"]

        # Verify WS event published
        recent_ws = notification_hub.list_notifications("tenant:kuro-group")
        assert any(
            n["event_type"] == "kanban.task_updated" and n["metadata"].get("task_id") == task["id"]
            for n in recent_ws
        )

        # Verify audit log recorded for task update
        audit_upd = client.get(
            "/api/admin/audit/logs?action=kanban.task_updated&page_size=20",
            headers=kuro_h,
        )
        assert audit_upd.status_code == 200, audit_upd.text
        assert any(log["resource_id"] == task["id"] for log in audit_upd.json())

        # Stale version_lock -> 409 Conflict
        stale_resp = client.patch(
            f"/api/admin/kanban/tasks/{task['id']}",
            headers=kuro_h,
            json={"status": "done", "version_lock": 1},
        )
        assert stale_resp.status_code == 409, stale_resp.text

        # Explicit null clears due_date, assignee_user_id, branch_id
        clear_resp = client.patch(
            f"/api/admin/kanban/tasks/{task['id']}",
            headers=kuro_h,
            json={
                "due_date": None,
                "assignee_user_id": None,
                "branch_id": None,
                "version_lock": 2,
            },
        )
        assert clear_resp.status_code == 200, clear_resp.text
        cleared = clear_resp.json()
        assert cleared["due_date"] is None
        assert cleared["assignee_user_id"] is None
        assert cleared["assignee_name"] == ""
        assert cleared["assignee_email"] == ""
        assert cleared["branch_id"] is None
        assert cleared["branch_name"] is None
        assert cleared["version_lock"] == 3
    finally:
        _cleanup_tasks("kuro-group", created_ids)


def test_kanban_delete_rbac_and_maintenance_tech_read_only(client: TestClient) -> None:
    kuro_owner_token = login_as(client, "owner@kuro.dev")
    kuro_seller_token = login_as(client, "seller@kuro.dev")
    owner_h = _headers(kuro_owner_token, "kuro-group")
    seller_h = _headers(kuro_seller_token, "kuro-group")

    marker = uuid4().hex[:8]
    tech_email = f"kanban-tech-{marker}@kuro.dev"
    created_ids: list[str] = []

    try:
        # Owner creates task
        owner_task = client.post(
            "/api/admin/kanban/tasks",
            headers=owner_h,
            json={"title": f"Owner Task {marker}"},
        )
        assert owner_task.status_code == 201, owner_task.text
        owner_task_id = owner_task.json()["id"]
        created_ids.append(owner_task_id)

        # Unrelated seller cannot delete owner's task -> 403
        seller_del_owner = client.delete(
            f"/api/admin/kanban/tasks/{owner_task_id}", headers=seller_h
        )
        assert seller_del_owner.status_code == 403, seller_del_owner.text

        # Seller creates their own task and CAN delete it
        seller_task = client.post(
            "/api/admin/kanban/tasks",
            headers=seller_h,
            json={"title": f"Seller Own Task {marker}"},
        )
        assert seller_task.status_code == 201, seller_task.text
        seller_task_id = seller_task.json()["id"]
        created_ids.append(seller_task_id)

        seller_del_self = client.delete(
            f"/api/admin/kanban/tasks/{seller_task_id}", headers=seller_h
        )
        assert seller_del_self.status_code == 200, seller_del_self.text
        assert seller_del_self.json() == {"deleted": True, "id": seller_task_id}
        created_ids.remove(seller_task_id)

        # Provision temporary maintenance_tech account
        tech_create = client.post(
            "/api/admin/maintenance/technicians",
            headers=owner_h,
            json={
                "email": tech_email,
                "full_name": "Read-Only Kanban Tech",
                "password": "TechPass123!",
                "ttl_days": 2,
            },
        )
        assert tech_create.status_code == 201, tech_create.text
        tech_uid = tech_create.json()["user_id"]
        tech_token = login_as(client, tech_email, password="TechPass123!")
        tech_h = _headers(tech_token, "kuro-group")

        # Defense-in-depth domain rule check
        assert can_delete_kanban_task(Role.MAINTENANCE_TECH, tech_email, tech_email) is False
        assert can_delete_kanban_task(None, tech_email, tech_email) is False

        # Maintenance tech is excluded from assignable team members
        board_with_tech = client.get("/api/admin/kanban/board", headers=owner_h).json()
        assert all(a["email"] != tech_email for a in board_with_tech["assignees"])
        assert (
            client.post(
                "/api/admin/kanban/tasks",
                headers=owner_h,
                json={"title": "Assign tech blocked", "assignee_user_id": tech_uid},
            ).status_code
            == 404
        )

        # Maintenance tech CAN read board & task detail
        assert client.get("/api/admin/kanban/board", headers=tech_h).status_code == 200
        assert (
            client.get(f"/api/admin/kanban/tasks/{owner_task_id}", headers=tech_h).status_code
            == 200
        )

        # Maintenance tech is strictly blocked (403) on ALL writes
        assert (
            client.post(
                "/api/admin/kanban/tasks",
                headers=tech_h,
                json={"title": "Tech write blocked"},
            ).status_code
            == 403
        )
        assert (
            client.patch(
                f"/api/admin/kanban/tasks/{owner_task_id}",
                headers=tech_h,
                json={"status": "done", "version_lock": 1},
            ).status_code
            == 403
        )
        assert (
            client.delete(f"/api/admin/kanban/tasks/{owner_task_id}", headers=tech_h).status_code
            == 403
        )
        assert (
            client.post(
                f"/api/admin/kanban/tasks/{owner_task_id}/comments",
                headers=tech_h,
                json={"body": "Tech comment blocked"},
            ).status_code
            == 403
        )

        # Owner deletes owner_task -> 200, audit recorded atomically, then GET returns 404
        owner_del = client.delete(f"/api/admin/kanban/tasks/{owner_task_id}", headers=owner_h)
        assert owner_del.status_code == 200, owner_del.text
        assert owner_del.json() == {"deleted": True, "id": owner_task_id}
        created_ids.remove(owner_task_id)
        del_audit = client.get(
            "/api/admin/audit/logs?action=kanban.task_deleted&page_size=20",
            headers=owner_h,
        )
        assert del_audit.status_code == 200, del_audit.text
        assert any(log["resource_id"] == owner_task_id for log in del_audit.json())
        assert (
            client.get(f"/api/admin/kanban/tasks/{owner_task_id}", headers=owner_h).status_code
            == 404
        )
    finally:
        _cleanup_tasks("kuro-group", created_ids)
        _cleanup_tech_user(tech_email)


def test_kanban_cross_tenant_isolation_and_force_rls(client: TestClient) -> None:
    kuro_owner_token = login_as(client, "owner@kuro.dev")
    volt_owner_token = login_as(client, "owner@volt.dev")
    kuro_h = _headers(kuro_owner_token, "kuro-group")
    volt_h = _headers(volt_owner_token, "volt-labs")

    marker = uuid4().hex[:8]
    created_ids: list[str] = []

    try:
        create_resp = client.post(
            "/api/admin/kanban/tasks",
            headers=kuro_h,
            json={"title": f"Kuro Secret Task {marker}"},
        )
        assert create_resp.status_code == 201, create_resp.text
        kuro_task_id = create_resp.json()["id"]
        created_ids.append(kuro_task_id)

        # Cross-tenant access from volt-labs returns 404 on every task endpoint
        assert (
            client.get(f"/api/admin/kanban/tasks/{kuro_task_id}", headers=volt_h).status_code == 404
        )
        assert (
            client.patch(
                f"/api/admin/kanban/tasks/{kuro_task_id}",
                headers=volt_h,
                json={"status": "done", "version_lock": 1},
            ).status_code
            == 404
        )
        assert (
            client.delete(f"/api/admin/kanban/tasks/{kuro_task_id}", headers=volt_h).status_code
            == 404
        )
        assert (
            client.post(
                f"/api/admin/kanban/tasks/{kuro_task_id}/comments",
                headers=volt_h,
                json={"body": "Cross-tenant comment"},
            ).status_code
            == 404
        )

        # Volt board never leaks kuro task
        volt_board = client.get("/api/admin/kanban/board", headers=volt_h)
        assert volt_board.status_code == 200, volt_board.text
        volt_tasks = [t for col in volt_board.json()["columns"].values() for t in col]
        assert not any(t["id"] == kuro_task_id for t in volt_tasks)

        # Verify FORCE RLS on both kanban_tasks & kanban_task_comments on both tenants
        for slug, hdrs in (("kuro-group", kuro_h), ("volt-labs", volt_h)):
            proof = client.get("/api/admin/isolation-proof", headers=hdrs)
            assert proof.status_code == 200, proof.text
            layer3 = proof.json()["layer_3_force_rls"]
            assert layer3["passed"] is True
            assert layer3["all_tables_forced"] is True
            tables = {t["table_name"]: t for t in layer3["tables"]}
            for table_name in ("kanban_tasks", "kanban_task_comments"):
                assert table_name in tables, f"Missing {table_name} in {slug}"
                assert tables[table_name]["rls_enabled"] is True
                assert tables[table_name]["rls_forced"] is True
            if slug == "kuro-group":
                assert len(tables) == 27
    finally:
        _cleanup_tasks("kuro-group", created_ids)
