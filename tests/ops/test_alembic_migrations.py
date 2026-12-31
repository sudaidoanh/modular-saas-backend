from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.platform.companies.infrastructure.repository import SqlAlchemyCompanyRepository
from app.shared_kernel.domain.constants import ModuleKey
from app.shared_kernel.domain.exceptions import TenantIsolationError
from app.shared_kernel.infrastructure.db.alembic_runner import (
    build_alembic_config,
    downgrade_schema,
    get_alembic_revisions,
    list_alembic_heads,
    upgrade_company_core,
    upgrade_company_module,
)
from app.shared_kernel.infrastructure.db.company_ddl import (
    CORE_COMPANY_TABLES,
    MODULE_PROVISION_ORDER,
    assert_safe_schema_name,
    drop_company_schema,
)
from app.shared_kernel.infrastructure.db.migration_cli import main as migration_cli_main
from app.shared_kernel.infrastructure.db.migrations import (
    get_migration_status,
    run_all_migrations,
    run_control_migrations,
)
from app.shared_kernel.infrastructure.db.session import (
    admin_transaction,
    company_session,
    control_session,
    owner_transaction,
)
from tests.conftest import login_as

REPO_ROOT = Path(__file__).resolve().parents[2]


def _run_alembic_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )


def test_alembic_heads_resolve_cleanly_with_no_branch_conflicts() -> None:
    heads = list_alembic_heads()
    expected = {
        "control": "ctrl_0002",
        "company": "comp_0002",
        "module_accounting": "mod_accounting_0001",
        "module_async_jobs": "mod_async_jobs_0002",
        "module_blog": "mod_blog_0001",
        "module_commerce": "mod_commerce_0001",
        "module_hrm": "mod_hrm_0001",
        "module_inventory": "mod_inventory_0001",
        "module_lookup": "mod_lookup_0001",
    }
    assert heads == expected

    proc = _run_alembic_cli("heads")
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    for rev_id in expected.values():
        assert rev_id in proc.stdout


def test_control_plane_alembic_version_and_migration_status(client: TestClient) -> None:
    assert client.get("/api/health/live").status_code == 200

    ctrl = run_control_migrations()
    assert ctrl["migration_engine"] == "alembic"
    assert ctrl["schemas"][0]["target_schema"] == "public"
    assert "ctrl_0002" in ctrl["schemas"][0]["alembic_revisions"]

    status = get_migration_status()
    assert status["migration_engine"] == "alembic"
    schemas_by_name = {s["target_schema"]: s for s in status["schemas"]}

    assert "ctrl_0002" in schemas_by_name["public"]["alembic_revisions"]
    assert "comp_0002" in schemas_by_name["company_kuro_group"]["alembic_revisions"]
    assert "comp_0002" in schemas_by_name["company_volt_labs"]["alembic_revisions"]
    assert len(schemas_by_name["company_kuro_group"]["alembic_revisions"]) >= 8
    assert len(schemas_by_name["company_volt_labs"]["alembic_revisions"]) >= 2


def test_company_alembic_versions_and_app_runtime_privilege_isolation(
    client: TestClient,
) -> None:
    result = run_all_migrations()
    assert result["migration_engine"] == "alembic"

    with owner_transaction() as conn:
        kuro_revs = set(get_alembic_revisions(conn, "company_kuro_group"))

    expected_kuro_revs = {"comp_0002"} | {
        "mod_async_jobs_0002" if mk == ModuleKey.ASYNC_JOBS else f"mod_{mk.value}_0001"
        for mk in MODULE_PROVISION_ORDER
    }
    assert expected_kuro_revs.issubset(kuro_revs)

    kuro_ctx = SqlAlchemyCompanyRepository().get_active_company_by_slug("kuro-group")
    with company_session(kuro_ctx) as conn, pytest.raises(DBAPIError):
        conn.execute(text("SELECT version_num FROM company_kuro_group.alembic_version")).all()

    with company_session(kuro_ctx) as conn, pytest.raises(DBAPIError):
        conn.execute(
            text(
                "INSERT INTO company_kuro_group.alembic_version (version_num) "
                "VALUES ('tampered_rev')"
            )
        )

    owner_token = login_as(client, "owner@kuro.dev")
    proof = client.get(
        "/api/admin/isolation-proof",
        headers={"Authorization": f"Bearer {owner_token}", "X-Company-Slug": "kuro-group"},
    )
    assert proof.status_code == 200, proof.text
    layer3 = proof.json()["layer_3_force_rls"]
    assert layer3["passed"] is True
    assert layer3["alembic_version_isolated"] is True
    assert len(layer3["tables"]) == 27
    assert all(t["table_name"] != "alembic_version" for t in layer3["tables"])


def test_disposable_tenant_schema_cli_and_programmatic_upgrade_downgrade_cycle(
    client: TestClient,
) -> None:
    assert client.get("/api/health/live").status_code == 200
    disposable_schema = "company_alembic_e2e_test"

    with owner_transaction() as conn:
        conn.execute(text(f"DROP SCHEMA IF EXISTS {disposable_schema} CASCADE"))

    try:
        # 1. CLI upgrade company@head
        up_core = _run_alembic_cli(
            "-x",
            "scope=company",
            "-x",
            f"schema={disposable_schema}",
            "upgrade",
            "company@head",
        )
        assert up_core.returncode == 0, f"stdout={up_core.stdout}\nstderr={up_core.stderr}"

        with owner_transaction() as conn:
            revs = get_alembic_revisions(conn, disposable_schema)
            assert revs == ["comp_0002"]

            rls_rows = (
                conn.execute(
                    text(
                        "SELECT c.relname AS table_name, c.relrowsecurity AS rls_enabled, "
                        "c.relforcerowsecurity AS rls_forced "
                        "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                        "WHERE n.nspname = :sname AND c.relkind = 'r' "
                        "AND c.relname <> 'alembic_version'"
                    ),
                    {"sname": disposable_schema},
                )
                .mappings()
                .all()
            )
            found_tables = {str(r["table_name"]): r for r in rls_rows}
            assert set(CORE_COMPANY_TABLES) == set(found_tables)
            assert all(
                bool(r["rls_enabled"]) and bool(r["rls_forced"]) for r in found_tables.values()
            )

            app_priv = bool(
                conn.execute(
                    text(
                        "SELECT has_table_privilege("
                        "'app_runtime', :tbl, 'SELECT, INSERT, UPDATE, DELETE')"
                    ),
                    {"tbl": f"{disposable_schema}.alembic_version"},
                ).scalar_one()
            )
            assert app_priv is False

        # 2. CLI current reports comp_0002
        cur_proc = _run_alembic_cli(
            "-x",
            "scope=company",
            "-x",
            f"schema={disposable_schema}",
            "current",
        )
        assert cur_proc.returncode == 0, f"stdout={cur_proc.stdout}\nstderr={cur_proc.stderr}"
        assert "comp_0002" in cur_proc.stdout

        # 3. Programmatic upgrade module_blog@head
        with owner_transaction() as conn:
            upgrade_company_module(conn, disposable_schema, ModuleKey.BLOG)
            revs_with_blog = set(get_alembic_revisions(conn, disposable_schema))
            assert revs_with_blog == {"comp_0002", "mod_blog_0001"}

            blog_rls = conn.execute(
                text(
                    "SELECT c.relrowsecurity, c.relforcerowsecurity "
                    "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE n.nspname = :sname AND c.relname = 'blog_posts'"
                ),
                {"sname": disposable_schema},
            ).one()
            assert bool(blog_rls[0]) is True
            assert bool(blog_rls[1]) is True

        # 4. Programmatic downgrade module_blog@base drops blog_posts cleanly, keeps core
        with owner_transaction() as conn:
            downgrade_schema(
                conn,
                "company",
                "module_blog@base",
                schema_name=disposable_schema,
            )
            assert get_alembic_revisions(conn, disposable_schema) == ["comp_0002"]
            blog_exists = conn.execute(
                text("SELECT to_regclass(:tbl)"),
                {"tbl": f"{disposable_schema}.blog_posts"},
            ).scalar_one()
            assert blog_exists is None
            branches_exists = conn.execute(
                text("SELECT to_regclass(:tbl)"),
                {"tbl": f"{disposable_schema}.branches"},
            ).scalar_one()
            assert branches_exists is not None

        # 5. CLI re-upgrade module_blog@head recreates blog_posts cleanly
        reup_blog = _run_alembic_cli(
            "-x",
            "scope=company",
            "-x",
            f"schema={disposable_schema}",
            "upgrade",
            "module_blog@head",
        )
        assert reup_blog.returncode == 0, f"stdout={reup_blog.stdout}\nstderr={reup_blog.stderr}"
        with owner_transaction() as conn:
            assert set(get_alembic_revisions(conn, disposable_schema)) == {
                "comp_0002",
                "mod_blog_0001",
            }
            blog_exists_again = conn.execute(
                text("SELECT to_regclass(:tbl)"),
                {"tbl": f"{disposable_schema}.blog_posts"},
            ).scalar_one()
            assert blog_exists_again is not None

        # 6. Offline SQL generation works cleanly
        offline = _run_alembic_cli(
            "-x",
            "scope=company",
            "-x",
            f"schema={disposable_schema}",
            "upgrade",
            "company@head",
            "--sql",
        )
        assert offline.returncode == 0, f"stdout={offline.stdout}\nstderr={offline.stderr}"
        assert disposable_schema in offline.stdout
    finally:
        with owner_transaction() as conn:
            conn.execute(text(f"DROP SCHEMA IF EXISTS {disposable_schema} CASCADE"))


def test_alembic_cli_and_runner_reject_unsafe_schema_name_fail_closed() -> None:
    proc = _run_alembic_cli(
        "-x",
        "scope=company",
        "-x",
        "schema=bad;drop",
        "upgrade",
        "company@head",
    )
    assert proc.returncode != 0
    assert "Unsafe PostgreSQL schema identifier" in (proc.stderr + proc.stdout)

    with pytest.raises(ValueError, match="Unsafe PostgreSQL schema identifier"):
        build_alembic_config("company", schema_name="bad;drop")

    with pytest.raises(ValueError, match="schema_name"):
        build_alembic_config("company", schema_name=None)

    with (
        owner_transaction() as conn,
        pytest.raises(ValueError, match="Unsafe PostgreSQL schema identifier"),
    ):
        get_alembic_revisions(conn, "bad;drop")


def test_migration_cli_supports_operator_flags(
    client: TestClient, capsys: pytest.CaptureFixture[str]
) -> None:
    assert client.get("/api/health/live").status_code == 200

    migration_cli_main(["--heads"])
    heads_out = json.loads(capsys.readouterr().out)
    assert heads_out["migration_engine"] == "alembic"
    assert len(heads_out["heads"]) == 9

    migration_cli_main(["--status"])
    status_out = json.loads(capsys.readouterr().out)
    assert status_out["migration_engine"] == "alembic"
    assert any(s["target_schema"] == "public" for s in status_out["schemas"])

    migration_cli_main(["--scope", "control"])
    ctrl_out = json.loads(capsys.readouterr().out)
    assert ctrl_out["migration_engine"] == "alembic"
    assert ctrl_out["schemas"][0]["target_schema"] == "public"
    assert "ctrl_0002" in ctrl_out["schemas"][0]["alembic_revisions"]

    # Reject --schema / --module with non-company scopes
    with pytest.raises(SystemExit, match="--schema is only valid with --scope company"):
        migration_cli_main(["--scope", "all", "--schema", "company_kuro_group"])
    with pytest.raises(SystemExit, match="--module is only valid with --scope company"):
        migration_cli_main(["--scope", "all", "--module", "blog"])
    with pytest.raises(SystemExit, match="--schema is only valid with --scope company"):
        migration_cli_main(["--scope", "control", "--schema", "company_kuro_group"])
    with pytest.raises(SystemExit, match="--module is only valid with --scope company"):
        migration_cli_main(["--scope", "control", "--module", "blog"])

    # Succeed with --scope company --schema (including whitespace stripping) and --module
    cli_schema = "company_alembic_cli_test"
    with owner_transaction() as conn:
        conn.execute(text(f"DROP SCHEMA IF EXISTS {cli_schema} CASCADE"))
    try:
        migration_cli_main(["--scope", "company", "--schema", f"  {cli_schema}  "])
        core_out = json.loads(capsys.readouterr().out)
        assert core_out["target_schema"] == cli_schema
        assert "comp_0002" in core_out["alembic_revisions"]

        migration_cli_main(
            ["--scope", "company", "--schema", f" {cli_schema} ", "--module", "blog"]
        )
        mod_out = json.loads(capsys.readouterr().out)
        assert mod_out["target_schema"] == cli_schema
        assert mod_out["module"] == "blog"
        assert set(mod_out["alembic_revisions"]) == {"comp_0002", "mod_blog_0001"}
    finally:
        with owner_transaction() as conn:
            conn.execute(text(f"DROP SCHEMA IF EXISTS {cli_schema} CASCADE"))
        with admin_transaction() as conn:
            conn.execute(
                text("DELETE FROM public.schema_migration_history WHERE target_schema = :schema"),
                {"schema": cli_schema},
            )


def test_app_runtime_denied_public_alembic_version_access(client: TestClient) -> None:
    assert client.get("/api/health/live").status_code == 200
    run_control_migrations()

    with control_session() as conn, pytest.raises(DBAPIError):
        conn.execute(text("SELECT version_num FROM public.alembic_version")).all()

    with control_session() as conn, pytest.raises(DBAPIError):
        conn.execute(
            text("INSERT INTO public.alembic_version (version_num) VALUES ('tampered_ctrl')")
        )


def test_company_alembic_fails_closed_for_non_owner_roles_and_trailing_newline(
    client: TestClient,
) -> None:
    assert client.get("/api/health/live").status_code == 200

    with pytest.raises(ValueError, match="Unsafe PostgreSQL schema identifier"):
        assert_safe_schema_name("company_kuro_group\n")

    with admin_transaction() as conn, pytest.raises(TenantIsolationError, match="msb_owner"):
        upgrade_company_core(conn, "company_kuro_group")

    with control_session() as conn, pytest.raises(TenantIsolationError, match="msb_owner"):
        upgrade_company_core(conn, "company_kuro_group")


def test_offline_sql_mode_emits_schema_and_alembic_version_hardening() -> None:
    ctrl_sql = _run_alembic_cli(
        "-x",
        "scope=control",
        "upgrade",
        "control@head",
        "--sql",
    )
    assert ctrl_sql.returncode == 0, f"stdout={ctrl_sql.stdout}\nstderr={ctrl_sql.stderr}"
    assert "SET LOCAL search_path TO public;" in ctrl_sql.stdout
    assert "REVOKE ALL ON TABLE public.alembic_version FROM PUBLIC, app_runtime;" in ctrl_sql.stdout
    assert "GRANT SELECT ON TABLE public.alembic_version TO msb_owner;" in ctrl_sql.stdout

    comp_sql = _run_alembic_cli(
        "-x",
        "scope=company",
        "-x",
        "schema=company_kuro_group",
        "upgrade",
        "company@head",
        "--sql",
    )
    assert comp_sql.returncode == 0, f"stdout={comp_sql.stdout}\nstderr={comp_sql.stderr}"
    assert "CREATE SCHEMA IF NOT EXISTS company_kuro_group;" in comp_sql.stdout
    assert "SET LOCAL search_path TO company_kuro_group, public;" in comp_sql.stdout
    assert (
        "REVOKE ALL ON TABLE company_kuro_group.alembic_version FROM PUBLIC, app_runtime;"
        in comp_sql.stdout
    )


def test_company_repo_provision_subscribe_purge_and_resubscribe_tracks_alembic_revisions(
    client: TestClient,
) -> None:
    assert client.get("/api/health/live").status_code == 200
    slug = f"alb-{uuid4().hex[:8]}"
    repo = SqlAlchemyCompanyRepository()
    ctx = repo.create_company_with_schema(
        slug=slug,
        name=f"Alembic Repo {slug}",
        industry="retail",
        owner_email=f"owner-{slug}@example.test",
        plan_code="starter",
    )
    try:
        with owner_transaction() as conn:
            assert set(get_alembic_revisions(conn, ctx.schema_name)) == {
                "comp_0002",
                "mod_blog_0001",
            }

        repo.subscribe_module(ctx, ModuleKey.HRM.value)
        with owner_transaction() as conn:
            assert set(get_alembic_revisions(conn, ctx.schema_name)) == {
                "comp_0002",
                "mod_blog_0001",
                "mod_hrm_0001",
            }
            assert (
                conn.execute(
                    text("SELECT to_regclass(:tbl)"),
                    {"tbl": f"{ctx.schema_name}.employees"},
                ).scalar_one()
                is not None
            )

        # Simulate retention purge downgrade of HRM, then re-subscribe via repository
        with owner_transaction() as conn:
            downgrade_schema(conn, "company", "module_hrm@base", schema_name=ctx.schema_name)
            assert "mod_hrm_0001" not in get_alembic_revisions(conn, ctx.schema_name)
            assert (
                conn.execute(
                    text("SELECT to_regclass(:tbl)"),
                    {"tbl": f"{ctx.schema_name}.employees"},
                ).scalar_one()
                is None
            )

        repo.subscribe_module(ctx, ModuleKey.HRM.value)
        with owner_transaction() as conn:
            assert "mod_hrm_0001" in get_alembic_revisions(conn, ctx.schema_name)
            assert (
                conn.execute(
                    text("SELECT to_regclass(:tbl)"),
                    {"tbl": f"{ctx.schema_name}.employees"},
                ).scalar_one()
                is not None
            )
    finally:
        with owner_transaction() as conn:
            drop_company_schema(conn, ctx.schema_name)
        with admin_transaction() as conn:
            conn.execute(
                text("DELETE FROM public.schema_migration_history WHERE target_schema = :schema"),
                {"schema": ctx.schema_name},
            )
            conn.execute(
                text("DELETE FROM public.companies WHERE id = :cid"),
                {"cid": ctx.company_id},
            )
