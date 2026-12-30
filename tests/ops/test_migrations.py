from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.platform.companies.infrastructure.repository import SqlAlchemyCompanyRepository
from app.shared_kernel.infrastructure.db.session import admin_transaction
from tests.conftest import login_as


def test_isolation_proof_reports_23_forced_rls_tables(client: TestClient) -> None:
    for email, slug in (("owner@kuro.dev", "kuro-group"), ("owner@volt.dev", "volt-labs")):
        token = login_as(client, email)
        headers = {"Authorization": f"Bearer {token}", "X-Company-Slug": slug}
        resp = client.get("/api/admin/isolation-proof", headers=headers)
        assert resp.status_code == 200, resp.text
        layer3 = resp.json()["layer_3_force_rls"]
        assert layer3["passed"] is True
        assert layer3["all_tables_forced"] is True
        tables = {t["table_name"]: t for t in layer3["tables"]}
        assert len(tables) == 23
        for table_name in ("audit_logs", "outbox_events", "idempotency_keys"):
            assert table_name in tables
            assert tables[table_name]["rls_enabled"] is True
            assert tables[table_name]["rls_forced"] is True


def test_platform_migrations_status_and_rbac(client: TestClient) -> None:
    owner_token = login_as(client, "owner@kuro.dev")
    owner_headers = {"Authorization": f"Bearer {owner_token}"}

    # Non-platform users are forbidden
    assert client.get("/api/platform/migrations/status", headers=owner_headers).status_code == 403
    assert client.post("/api/platform/migrations/run", headers=owner_headers).status_code == 403

    platform_token = login_as(client, "platform@nexus.dev")
    platform_headers = {"Authorization": f"Bearer {platform_token}"}

    resp = client.get("/api/platform/migrations/status", headers=platform_headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()

    assert body["latest_control_version"] == "0004_idempotency_and_security"
    assert body["latest_company_version"] == "0005_version_lock_and_idempotency_23_tables"
    assert body["total_control_migrations"] == 4
    assert body["total_company_migrations"] == 5

    schemas_by_name = {s["target_schema"]: s for s in body["schemas"]}
    assert "public" in schemas_by_name
    pub = schemas_by_name["public"]
    assert pub["company_slug"] is None
    assert pub["status"] == "active"
    assert pub["applied_count"] == 4
    assert pub["expected_count"] == 4
    assert pub["latest_version"] == "0004_idempotency_and_security"
    assert pub["up_to_date"] is True
    assert pub["last_applied_at"] is not None

    assert "company_kuro_group" in schemas_by_name
    assert "company_volt_labs" in schemas_by_name
    for schema_name, entry in schemas_by_name.items():
        if schema_name == "public":
            continue
        assert entry["applied_count"] == 5
        assert entry["expected_count"] == 5
        assert entry["latest_version"] == "0005_version_lock_and_idempotency_23_tables"
        assert entry["up_to_date"] is True
        assert entry["last_applied_at"] is not None


def test_platform_migrations_run_idempotent_and_migrates_suspended_companies(
    client: TestClient,
) -> None:
    platform_token = login_as(client, "platform@nexus.dev")
    platform_headers = {"Authorization": f"Bearer {platform_token}"}

    first = client.post("/api/platform/migrations/run", headers=platform_headers)
    assert first.status_code == 200, first.text
    second = client.post("/api/platform/migrations/run", headers=platform_headers)
    assert second.status_code == 200, second.text
    second_body = second.json()
    assert second_body["applied_count"] == 0
    assert second_body["skipped_count"] >= 14
    assert second_body["latest_control_version"] == "0004_idempotency_and_security"
    assert second_body["latest_company_version"] == "0005_version_lock_and_idempotency_23_tables"

    # Suspend volt-labs and remove its latest migration record to prove suspended companies migrate
    repo = SqlAlchemyCompanyRepository()
    volt = repo.get_active_company_by_slug("volt-labs")
    try:
        susp = client.patch(
            f"/api/platform/companies/{volt.company_id}/status",
            headers=platform_headers,
            json={"status": "suspended"},
        )
        assert susp.status_code == 200, susp.text

        with admin_transaction() as conn:
            conn.execute(
                text(
                    "DELETE FROM public.schema_migration_history "
                    "WHERE target_schema = :schema "
                    "AND version = '0005_version_lock_and_idempotency_23_tables'"
                ),
                {"schema": volt.schema_name},
            )

        status_before = client.get("/api/platform/migrations/status", headers=platform_headers)
        assert status_before.status_code == 200
        volt_before = next(
            s for s in status_before.json()["schemas"] if s["target_schema"] == volt.schema_name
        )
        assert volt_before["status"] == "suspended"
        assert volt_before["up_to_date"] is False
        assert volt_before["applied_count"] == 4

        rerun = client.post("/api/platform/migrations/run", headers=platform_headers)
        assert rerun.status_code == 200, rerun.text
        assert rerun.json()["applied_count"] == 1

        rerun_again = client.post("/api/platform/migrations/run", headers=platform_headers)
        assert rerun_again.status_code == 200, rerun_again.text
        assert rerun_again.json()["applied_count"] == 0

        status_after = client.get("/api/platform/migrations/status", headers=platform_headers)
        assert status_after.status_code == 200
        volt_after = next(
            s for s in status_after.json()["schemas"] if s["target_schema"] == volt.schema_name
        )
        assert volt_after["status"] == "suspended"
        assert volt_after["up_to_date"] is True
        assert volt_after["applied_count"] == 5
    finally:
        client.patch(
            f"/api/platform/companies/{volt.company_id}/status",
            headers=platform_headers,
            json={"status": "active"},
        )
        client.post("/api/platform/migrations/run", headers=platform_headers)


def test_migration_cli_prints_json_summary(
    client: TestClient, capsys: pytest.CaptureFixture[str]
) -> None:
    from app.shared_kernel.infrastructure.db.migration_cli import main

    # Ensure client fixture bootstrapped DB first
    assert client.get("/api/health/live").status_code == 200

    main()
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["applied_count"] == 0
    assert payload["latest_control_version"] == "0004_idempotency_and_security"
    assert payload["latest_company_version"] == "0005_version_lock_and_idempotency_23_tables"
    assert isinstance(payload["schemas"], list)
    assert any(s["target_schema"] == "public" for s in payload["schemas"])


def test_migration_checksum_drift_raises_runtime_error(client: TestClient) -> None:
    from app.shared_kernel.infrastructure.db.migrations import run_all_migrations

    assert client.get("/api/health/live").status_code == 200

    target_schema = "public"
    target_version = "0003_schema_migration_history"
    with admin_transaction() as conn:
        original_checksum = str(
            conn.execute(
                text(
                    "SELECT checksum FROM public.schema_migration_history "
                    "WHERE target_schema = :schema AND version = :ver"
                ),
                {"schema": target_schema, "ver": target_version},
            ).scalar_one()
        )

    try:
        with admin_transaction() as conn:
            conn.execute(
                text(
                    "UPDATE public.schema_migration_history "
                    "SET checksum = :tampered "
                    "WHERE target_schema = :schema AND version = :ver"
                ),
                {
                    "tampered": "0" * 64,
                    "schema": target_schema,
                    "ver": target_version,
                },
            )

        with pytest.raises(RuntimeError, match="checksum drift"):
            run_all_migrations()
    finally:
        with admin_transaction() as conn:
            conn.execute(
                text(
                    "UPDATE public.schema_migration_history "
                    "SET checksum = :orig "
                    "WHERE target_schema = :schema AND version = :ver"
                ),
                {
                    "orig": original_checksum,
                    "schema": target_schema,
                    "ver": target_version,
                },
            )

    restored = run_all_migrations()
    assert restored["applied_count"] == 0
