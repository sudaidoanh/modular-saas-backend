from __future__ import annotations

from uuid import uuid4

from fastapi.testclient import TestClient

from tests.conftest import login_as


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

    # Verify live 3-layer PostgreSQL isolation proof across all 15 company tables
    proof = client.get("/api/admin/isolation-proof", headers=headers).json()
    assert proof["layer_1_schema"]["passed"] is True
    assert proof["layer_1_schema"]["schema_name"] == "company_kuro_group"
    assert proof["layer_2_db_role"]["passed"] is True
    assert proof["layer_2_db_role"]["rolbypassrls"] is False
    assert proof["layer_3_force_rls"]["passed"] is True
    assert proof["layer_3_force_rls"]["spoofed_company_visible_branches"] == 0
    assert proof["layer_3_force_rls"]["cross_company_write_blocked"] is True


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
        # Best-effort cleanup in case test failed before archiving
        client.delete(f"/api/admin/branches/{branch_id}", headers=owner_headers)
