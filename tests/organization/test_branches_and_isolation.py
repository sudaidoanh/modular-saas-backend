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
