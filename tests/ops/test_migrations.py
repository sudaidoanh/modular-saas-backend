from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.platform.companies.infrastructure.repository import SqlAlchemyCompanyRepository
from app.shared_kernel.domain.constants import DB_OWNER_ROLE
from app.shared_kernel.infrastructure.db.company_ddl import CORE_COMPANY_TABLES
from app.shared_kernel.infrastructure.db.migrations import run_all_migrations
from app.shared_kernel.infrastructure.db.session import admin_transaction
from tests.conftest import login_as


def test_isolation_proof_reports_25_forced_rls_tables(client: TestClient) -> None:
    for email, slug in (("owner@kuro.dev", "kuro-group"), ("owner@volt.dev", "volt-labs")):
        token = login_as(client, email)
        headers = {"Authorization": f"Bearer {token}", "X-Company-Slug": slug}
        resp = client.get("/api/admin/isolation-proof", headers=headers)
        assert resp.status_code == 200, resp.text
        layer3 = resp.json()["layer_3_force_rls"]
        assert layer3["passed"] is True
        assert layer3["all_tables_forced"] is True
        tables = {t["table_name"]: t for t in layer3["tables"]}
        if slug == "kuro-group":
            assert len(tables) == 27
        else:
            assert len(tables) >= len(CORE_COMPANY_TABLES)
        for table_name in (
            "audit_logs",
            "outbox_events",
            "idempotency_keys",
            "maintenance_access_requests",
            "tenant_messages",
            "kanban_tasks",
            "kanban_task_comments",
        ):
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

    assert body["latest_control_version"] == "0007_phase4c_messaging_and_support_kanban"
    assert body["latest_company_version"] == "0010_tenant_kanban_board"
    assert body["total_control_migrations"] == 7
    assert body["total_company_migrations"] == 10
    assert body["tenant_migrations_managed_by"] == DB_OWNER_ROLE

    schemas_by_name = {s["target_schema"]: s for s in body["schemas"]}
    assert "public" in schemas_by_name
    pub = schemas_by_name["public"]
    assert pub["company_slug"] is None
    assert pub["status"] == "active"
    assert pub["applied_count"] == 7
    assert pub["expected_count"] == 7
    assert pub["latest_version"] == "0007_phase4c_messaging_and_support_kanban"
    assert pub["up_to_date"] is True
    assert pub["last_applied_at"] is not None

    assert "company_kuro_group" in schemas_by_name
    assert "company_volt_labs" in schemas_by_name
    for schema_name, entry in schemas_by_name.items():
        if schema_name == "public":
            continue
        assert entry["applied_count"] == 10
        assert entry["expected_count"] == 10
        assert entry["latest_version"] == "0010_tenant_kanban_board"
        assert entry["up_to_date"] is True
        assert entry["last_applied_at"] is not None
        assert entry["executed_by_role"] == DB_OWNER_ROLE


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
    assert second_body["skipped_count"] == 7
    assert second_body["latest_control_version"] == "0007_phase4c_messaging_and_support_kanban"
    assert second_body["latest_company_version"] == "0010_tenant_kanban_board"
    assert len(second_body["schemas"]) == 1
    assert second_body["schemas"][0]["target_schema"] == "public"

    # Suspend volt-labs and remove its latest migration record:
    # Platform Admin endpoint must NOT touch tenant schema, while DB-owner run_all_migrations DOES.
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
                    "AND version = '0010_tenant_kanban_board'"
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
        assert volt_before["applied_count"] == 9

        # Platform Admin run only checks public -> 0 applied on tenant schema
        plat_run = client.post("/api/platform/migrations/run", headers=platform_headers)
        assert plat_run.status_code == 200, plat_run.text
        assert plat_run.json()["applied_count"] == 0

        # DB-owner migration worker migrates suspended company as msb_owner
        rerun = run_all_migrations()
        assert rerun["applied_count"] == 1

        rerun_again = run_all_migrations()
        assert rerun_again["applied_count"] == 0

        status_after = client.get("/api/platform/migrations/status", headers=platform_headers)
        assert status_after.status_code == 200
        volt_after = next(
            s for s in status_after.json()["schemas"] if s["target_schema"] == volt.schema_name
        )
        assert volt_after["status"] == "suspended"
        assert volt_after["up_to_date"] is True
        assert volt_after["applied_count"] == 10
        assert volt_after["executed_by_role"] == DB_OWNER_ROLE
    finally:
        client.patch(
            f"/api/platform/companies/{volt.company_id}/status",
            headers=platform_headers,
            json={"status": "active"},
        )
        run_all_migrations()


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
    assert payload["latest_control_version"] == "0007_phase4c_messaging_and_support_kanban"
    assert payload["latest_company_version"] == "0010_tenant_kanban_board"
    assert payload["tenant_migrations_managed_by"] == DB_OWNER_ROLE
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
