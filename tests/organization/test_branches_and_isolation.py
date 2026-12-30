from __future__ import annotations

from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from sqlalchemy import text

from app.organization.branches.infrastructure.repository import SqlAlchemyBranchRepository
from app.platform.companies.infrastructure.repository import SqlAlchemyCompanyRepository
from app.shared_kernel.infrastructure.db.session import company_session, control_session
from tests.conftest import login_as


def _hard_delete_kuro_branches(branch_ids: list[str]) -> None:
    ctx = SqlAlchemyCompanyRepository().get_active_company_by_slug("kuro-group")
    with company_session(ctx) as conn:
        for bid in branch_ids:
            conn.execute(text("DELETE FROM branches WHERE id = :id"), {"id": UUID(bid)})
        conn.execute(
            text(
                "DELETE FROM branches "
                "WHERE code LIKE 'TMP-%' OR code LIKE 'BRA-%' OR code LIKE 'BRB-%' "
                "OR code LIKE 'BRC-%'"
            )
        )


def test_k8s_probes_branches_and_three_layer_company_isolation(client: TestClient) -> None:
    assert client.get("/api/health/live").status_code == 200
    assert client.get("/api/health/ready").status_code == 200

    token = login_as(client, "owner@kuro.dev")
    headers = {"Authorization": f"Bearer {token}", "X-Company-Slug": "kuro-group"}

    # Create a new self-managed branch
    code = f"BR-{str(uuid4())[:4].upper()}"
    created = client.post(
        "/api/admin/branches",
        headers=headers,
        json={"code": code, "name": "Da Nang Flagship", "city": "Da Nang", "manager_name": "An"},
    )
    assert created.status_code == 201, created.text
    created_branch_id = created.json()["id"]

    try:
        # Verify live 3-layer PostgreSQL isolation proof across all >= 22 company tables
        proof = client.get("/api/admin/isolation-proof", headers=headers).json()
        assert proof["layer_1_schema"]["passed"] is True
        assert proof["layer_1_schema"]["schema_name"] == "company_kuro_group"
        assert proof["layer_2_db_role"]["passed"] is True
        assert proof["layer_2_db_role"]["rolbypassrls"] is False
        assert proof["layer_3_force_rls"]["passed"] is True
        assert proof["layer_3_force_rls"]["all_tables_forced"] is True
        assert len(proof["layer_3_force_rls"]["tables"]) >= 22
        assert proof["layer_3_force_rls"]["spoofed_company_visible_branches"] == 0
        assert proof["layer_3_force_rls"]["cross_company_write_blocked"] is True
    finally:
        _hard_delete_kuro_branches([created_branch_id])


def test_branch_edit_and_safe_archive_guards(client: TestClient) -> None:
    owner_token = login_as(client, "owner@kuro.dev")
    owner_headers = {"Authorization": f"Bearer {owner_token}", "X-Company-Slug": "kuro-group"}

    seller_token = login_as(client, "seller@kuro.dev")
    seller_headers = {"Authorization": f"Bearer {seller_token}", "X-Company-Slug": "kuro-group"}

    # 1. Create a temporary branch with unique code TMP-{hex4}
    temp_code = f"TMP-{str(uuid4())[:4].upper()}"
    created = client.post(
        "/api/admin/branches",
        headers=owner_headers,
        json={
            "code": temp_code,
            "name": "Temporary Branch",
            "city": "Hanoi",
            "address": "10 Trang Tien",
            "manager_name": "Linh",
        },
    )
    assert created.status_code == 201, created.text
    branch_id = created.json()["id"]

    try:
        # 2. Edit its name, city, and manager_name via PATCH
        patched = client.patch(
            f"/api/admin/branches/{branch_id}",
            headers=owner_headers,
            json={
                "name": "Temporary Branch Updated",
                "city": "Hue",
                "manager_name": "Binh",
            },
        )
        assert patched.status_code == 200, patched.text
        updated = patched.json()
        assert updated["id"] == branch_id
        assert updated["code"] == temp_code
        assert updated["name"] == "Temporary Branch Updated"
        assert updated["city"] == "Hue"
        assert updated["address"] == "10 Trang Tien"
        assert updated["manager_name"] == "Binh"
        assert updated["is_headquarters"] is False
        assert updated["is_active"] is True
        assert "created_at" in updated

        # RBAC guard: seller lacks Permission.BRANCHES_MANAGE
        assert (
            client.patch(
                f"/api/admin/branches/{branch_id}",
                headers=seller_headers,
                json={"name": "Unauthorized"},
            ).status_code
            == 403
        )
        assert (
            client.delete(
                f"/api/admin/branches/{branch_id}",
                headers=seller_headers,
            ).status_code
            == 403
        )

        # Missing branch returns 404
        missing_id = str(uuid4())
        assert (
            client.patch(
                f"/api/admin/branches/{missing_id}",
                headers=owner_headers,
                json={"name": "Ghost"},
            ).status_code
            == 404
        )
        assert (
            client.delete(
                f"/api/admin/branches/{missing_id}",
                headers=owner_headers,
            ).status_code
            == 404
        )

        # 3. Archive it via DELETE -> 200, is_active is False
        archived = client.delete(f"/api/admin/branches/{branch_id}", headers=owner_headers)
        assert archived.status_code == 200, archived.text
        archived_body = archived.json()
        assert archived_body["id"] == branch_id
        assert archived_body["is_active"] is False

        # Reactivate via PATCH, test no-op PATCH and blank name guard, then deactivate via PATCH
        reactivated = client.patch(
            f"/api/admin/branches/{branch_id}",
            headers=owner_headers,
            json={"is_active": True},
        )
        assert reactivated.status_code == 200, reactivated.text
        assert reactivated.json()["is_active"] is True

        noop = client.patch(
            f"/api/admin/branches/{branch_id}",
            headers=owner_headers,
            json={},
        )
        assert noop.status_code == 200, noop.text
        assert noop.json()["name"] == "Temporary Branch Updated"

        blank_name = client.patch(
            f"/api/admin/branches/{branch_id}",
            headers=owner_headers,
            json={"name": "   "},
        )
        assert blank_name.status_code == 422, blank_name.text

        deactivated = client.patch(
            f"/api/admin/branches/{branch_id}",
            headers=owner_headers,
            json={"is_active": False},
        )
        assert deactivated.status_code == 200, deactivated.text
        assert deactivated.json()["is_active"] is False

        # 4. Attempt to archive or deactivate HQ branch -> 422
        branches_resp = client.get("/api/admin/branches", headers=owner_headers)
        assert branches_resp.status_code == 200
        hq = next(b for b in branches_resp.json() if b["is_headquarters"] is True)

        hq_delete = client.delete(f"/api/admin/branches/{hq['id']}", headers=owner_headers)
        assert hq_delete.status_code == 422, hq_delete.text

        hq_deactivate = client.patch(
            f"/api/admin/branches/{hq['id']}",
            headers=owner_headers,
            json={"is_active": False},
        )
        assert hq_deactivate.status_code == 422, hq_deactivate.text
    finally:
        _hard_delete_kuro_branches([branch_id])


def test_get_default_branch_id_ignores_inactive_branches(client: TestClient) -> None:
    ctx = SqlAlchemyCompanyRepository().get_active_company_by_slug("kuro-group")
    inactive_branch_id = uuid4()
    inactive_code = f"TMP-{str(uuid4())[:4].upper()}"

    with company_session(ctx) as conn:
        conn.execute(
            text(
                "INSERT INTO branches "
                "(id, company_id, code, name, is_headquarters, is_active, created_at) "
                "VALUES (:id, :cid, :code, 'Archived Old HQ', TRUE, FALSE, "
                "'2000-01-01T00:00:00+00:00')"
            ),
            {"id": inactive_branch_id, "cid": ctx.company_id, "code": inactive_code},
        )

    try:
        default_id = SqlAlchemyBranchRepository().get_default_branch_id(ctx)
        assert default_id != inactive_branch_id
    finally:
        _hard_delete_kuro_branches([str(inactive_branch_id)])


def test_branch_manager_scope_enforcement_on_branch_crud(client: TestClient) -> None:
    owner_token = login_as(client, "owner@kuro.dev")
    owner_headers = {"Authorization": f"Bearer {owner_token}", "X-Company-Slug": "kuro-group"}

    branch_a_resp = client.post(
        "/api/admin/branches",
        headers=owner_headers,
        json={"code": f"BRA-{str(uuid4())[:4].upper()}", "name": "Scoped Branch A"},
    )
    assert branch_a_resp.status_code == 201, branch_a_resp.text
    branch_a_id = branch_a_resp.json()["id"]

    branch_b_resp = client.post(
        "/api/admin/branches",
        headers=owner_headers,
        json={"code": f"BRB-{str(uuid4())[:4].upper()}", "name": "Other Branch B"},
    )
    assert branch_b_resp.status_code == 201, branch_b_resp.text
    branch_b_id = branch_b_resp.json()["id"]

    manager_email = f"branch-mgr-{uuid4().hex[:8]}@kuro.dev"
    manager_password = "TempManager123!"
    manager_user_id: str | None = None

    try:
        invited = client.post(
            "/api/admin/team",
            headers=owner_headers,
            json={
                "email": manager_email,
                "full_name": "Scoped Branch Manager",
                "password": manager_password,
                "role": "branch_manager",
                "branch_id": branch_a_id,
            },
        )
        assert invited.status_code == 201, invited.text
        manager_user_id = invited.json()["user_id"]

        mgr_token = login_as(client, manager_email, manager_password)
        mgr_headers = {"Authorization": f"Bearer {mgr_token}", "X-Company-Slug": "kuro-group"}

        # Branch-scoped user cannot create new company branches
        create_attempt = client.post(
            "/api/admin/branches",
            headers=mgr_headers,
            json={"code": f"BRC-{str(uuid4())[:4].upper()}", "name": "Forbidden Branch C"},
        )
        assert create_attempt.status_code == 403, create_attempt.text

        # Branch-scoped user cannot edit or archive a different branch (Branch B)
        patch_other = client.patch(
            f"/api/admin/branches/{branch_b_id}",
            headers=mgr_headers,
            json={"name": "Hijacked Branch B"},
        )
        assert patch_other.status_code == 403, patch_other.text

        delete_other = client.delete(
            f"/api/admin/branches/{branch_b_id}",
            headers=mgr_headers,
        )
        assert delete_other.status_code == 403, delete_other.text

        # Branch-scoped user CAN edit their own assigned Branch A
        patch_own = client.patch(
            f"/api/admin/branches/{branch_a_id}",
            headers=mgr_headers,
            json={"city": "Can Tho", "manager_name": "Scoped Manager"},
        )
        assert patch_own.status_code == 200, patch_own.text
        assert patch_own.json()["city"] == "Can Tho"
        assert patch_own.json()["manager_name"] == "Scoped Manager"

        # Validation: city max_length=80, manager_name max_length=120
        assert (
            client.patch(
                f"/api/admin/branches/{branch_a_id}",
                headers=mgr_headers,
                json={"city": "C" * 81},
            ).status_code
            == 422
        )
        assert (
            client.patch(
                f"/api/admin/branches/{branch_a_id}",
                headers=mgr_headers,
                json={"manager_name": "M" * 121},
            ).status_code
            == 422
        )
    finally:
        if manager_user_id:
            client.delete(f"/api/admin/team/{manager_user_id}", headers=owner_headers)
        with control_session() as conn:
            conn.execute(
                text("DELETE FROM public.users WHERE lower(email) = lower(:email)"),
                {"email": manager_email},
            )
        _hard_delete_kuro_branches([branch_a_id, branch_b_id])
