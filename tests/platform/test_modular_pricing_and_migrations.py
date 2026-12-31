from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import text

from app.bootstrap.seed import initialize_company_workspace
from app.platform.companies.infrastructure.repository import SqlAlchemyCompanyRepository
from app.shared_kernel.domain.constants import DB_OWNER_ROLE, ModuleKey, Role
from app.shared_kernel.domain.value_objects import CompanyContext
from app.shared_kernel.infrastructure.db.company_ddl import (
    CORE_COMPANY_TABLES,
    MODULE_TABLE_GROUPS,
    drop_company_schema,
)
from app.shared_kernel.infrastructure.db.session import (
    admin_transaction,
    control_session,
    owner_transaction,
)
from app.shared_kernel.infrastructure.payment.sandbox_gateway import SandboxPaymentGateway
from app.shared_kernel.infrastructure.security.jwt_service import (
    create_customer_portal_token,
    hash_password,
)
from tests.conftest import login_as


def _send_signed_webhook(
    client: TestClient, company_slug: str, payload: dict[str, object]
) -> dict[str, object]:
    raw = json.dumps(payload).encode("utf-8")
    sig = SandboxPaymentGateway().sign_webhook_payload(raw)
    resp = client.post(
        "/api/payments/webhook",
        headers={"X-Company-Slug": company_slug, "X-Sandbox-Signature": sig},
        content=raw,
    )
    assert resp.status_code == 200, resp.text
    return dict(resp.json())


@contextmanager
def _ephemeral_company(
    plan_code: str = "starter",
) -> Iterator[tuple[CompanyContext, str, str]]:
    slug = f"mod-{uuid4().hex[:8]}"
    owner_email = f"owner-{slug}@example.test"
    password = "TestPassword123!"
    repo = SqlAlchemyCompanyRepository()
    ctx = repo.create_company_with_schema(
        slug=slug,
        name=f"Mod Test {slug}",
        industry="retail",
        owner_email=owner_email,
        plan_code=plan_code,
    )
    initialize_company_workspace(ctx)

    user_id = uuid4()
    with admin_transaction() as conn:
        conn.execute(
            text(
                "INSERT INTO public.users (id, email, full_name, password_hash, is_platform_admin) "
                "VALUES (:id, :email, :name, :pw, FALSE)"
            ),
            {
                "id": user_id,
                "email": owner_email,
                "name": f"Owner {slug}",
                "pw": hash_password(password),
            },
        )
        conn.execute(
            text(
                "INSERT INTO public.company_memberships (id, user_id, company_id, role) "
                "VALUES (:id, :uid, :cid, :role)"
            ),
            {
                "id": uuid4(),
                "uid": user_id,
                "cid": ctx.company_id,
                "role": Role.COMPANY_OWNER.value,
            },
        )
    try:
        yield ctx, owner_email, password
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
            conn.execute(
                text("DELETE FROM public.users WHERE id = :uid"),
                {"uid": user_id},
            )


def _schema_tables(schema_name: str) -> set[str]:
    with control_session() as conn:
        rows = conn.execute(
            text(
                "SELECT tablename FROM pg_tables "
                "WHERE schemaname = :schema AND tablename <> 'alembic_version'"
            ),
            {"schema": schema_name},
        ).all()
    return {str(r[0]) for r in rows}


def test_new_company_migrates_only_core_and_blog_as_msb_owner(client: TestClient) -> None:
    assert client.get("/api/health/live").status_code == 200
    with _ephemeral_company(plan_code="starter") as (ctx, owner_email, password):
        tables = _schema_tables(ctx.schema_name)
        expected = set(CORE_COMPANY_TABLES) | {"blog_posts"}
        assert tables == expected
        assert "products" not in tables
        assert "orders" not in tables
        assert "employees" not in tables
        assert "branch_inventory" not in tables

        with control_session() as conn:
            hist_rows = (
                conn.execute(
                    text(
                        "SELECT version, executed_by_role FROM public.schema_migration_history "
                        "WHERE target_schema = :schema"
                    ),
                    {"schema": ctx.schema_name},
                )
                .mappings()
                .all()
            )
        assert len(hist_rows) > 0
        assert all(str(r["executed_by_role"]) == DB_OWNER_ROLE for r in hist_rows)
        assert any(str(r["version"]) == "module_blog_v1" for r in hist_rows)

        token = login_as(client, owner_email, password)
        headers = {"Authorization": f"Bearer {token}", "X-Company-Slug": ctx.slug}

        # Isolation proof passes dynamically for partial-module tenant!
        proof = client.get("/api/admin/isolation-proof", headers=headers)
        assert proof.status_code == 200, proof.text
        layer3 = proof.json()["layer_3_force_rls"]
        assert layer3["passed"] is True
        assert layer3["all_tables_forced"] is True
        assert len(layer3["tables"]) == len(expected)

        # Dashboard works cleanly even without commerce/hrm/accounting tables
        dash = client.get("/api/admin/dashboard", headers=headers)
        assert dash.status_code == 200, dash.text
        assert dash.json()["metrics"]["product_count"] == 0
        assert dash.json()["metrics"]["employee_count"] == 0


def test_plan_upgrade_changes_discount_and_branches_without_unlocking_modules(
    client: TestClient,
) -> None:
    assert client.get("/api/health/live").status_code == 200
    with _ephemeral_company(plan_code="starter") as (ctx, owner_email, password):
        token = login_as(client, owner_email, password)
        headers = {"Authorization": f"Bearer {token}", "X-Company-Slug": ctx.slug}

        # Starter: 0% discount, max_branches=3, commerce locked (402)
        b_starter = client.get("/api/admin/billing", headers=headers).json()
        assert b_starter["plan_code"] == "starter"
        assert b_starter["max_branches"] == 3
        assert b_starter["module_discount_pct"] == 0
        cat_starter = {m["code"]: m for m in b_starter["module_catalog"]}
        assert cat_starter["commerce"]["base_monthly_price_cents"] == 4900
        assert cat_starter["commerce"]["effective_price_cents"] == 4900
        assert cat_starter["blog"]["status"] == "active"
        assert cat_starter["commerce"]["status"] == "not_subscribed"

        assert client.get("/api/admin/products", headers=headers).status_code == 402

        # Upgrade to Growth (15% discount, max_branches=10) -> commerce STILL 402
        _send_signed_webhook(
            client,
            ctx.slug,
            {
                "flow_type": "subscription",
                "reference_id": str(uuid4()),
                "intent_id": f"pi_sub_{uuid4().hex[:8]}",
                "plan_code": "growth",
                "event_type": "payment.succeeded",
                "idempotency_key": f"upg-growth-{uuid4()}",
            },
        )
        b_growth = client.get("/api/admin/billing", headers=headers).json()
        assert b_growth["plan_code"] == "growth"
        assert b_growth["max_branches"] == 10
        assert b_growth["module_discount_pct"] == 15
        cat_growth = {m["code"]: m for m in b_growth["module_catalog"]}
        assert cat_growth["commerce"]["effective_price_cents"] == 4165
        assert client.get("/api/admin/products", headers=headers).status_code == 402

        # Upgrade to Enterprise (30% discount, max_branches=50) -> commerce STILL 402
        _send_signed_webhook(
            client,
            ctx.slug,
            {
                "flow_type": "subscription",
                "reference_id": str(uuid4()),
                "intent_id": f"pi_sub_{uuid4().hex[:8]}",
                "plan_code": "enterprise",
                "event_type": "payment.succeeded",
                "idempotency_key": f"upg-ent-{uuid4()}",
            },
        )
        b_ent = client.get("/api/admin/billing", headers=headers).json()
        assert b_ent["plan_code"] == "enterprise"
        assert b_ent["max_branches"] == 50
        assert b_ent["module_discount_pct"] == 30
        cat_ent = {m["code"]: m for m in b_ent["module_catalog"]}
        assert cat_ent["commerce"]["effective_price_cents"] == 3430
        assert client.get("/api/admin/products", headers=headers).status_code == 402


def test_module_dependency_enforcement_and_db_owner_per_module_migration(
    client: TestClient,
) -> None:
    assert client.get("/api/health/live").status_code == 200
    with _ephemeral_company(plan_code="growth") as (ctx, owner_email, password):
        token = login_as(client, owner_email, password)
        headers = {"Authorization": f"Bearer {token}", "X-Company-Slug": ctx.slug}

        # Subscribing inventory before commerce fails 409
        dep_fail = client.post("/api/admin/billing/modules/inventory/subscribe", headers=headers)
        assert dep_fail.status_code == 409, dep_fail.text

        # Subscribe commerce -> immediate msb_owner DDL creates commerce tables with FORCE RLS
        sub_comm = client.post("/api/admin/billing/modules/commerce/subscribe", headers=headers)
        assert sub_comm.status_code == 200, sub_comm.text
        sub_comm_body = sub_comm.json()
        assert sub_comm_body["status"] == "active"
        assert sub_comm_body["effective_price_cents"] == 4165  # 15% off $49

        tables_after_comm = _schema_tables(ctx.schema_name)
        for tbl in MODULE_TABLE_GROUPS[ModuleKey.COMMERCE]:
            assert tbl in tables_after_comm
        assert "branch_inventory" not in tables_after_comm

        # Idempotent re-subscribe succeeds cleanly
        resub = client.post("/api/admin/billing/modules/commerce/subscribe", headers=headers)
        assert resub.status_code == 200, resub.text

        # Verify migration ledger records msb_owner for module_commerce_v1
        with control_session() as conn:
            row = (
                conn.execute(
                    text(
                        "SELECT executed_by_role FROM public.schema_migration_history "
                        "WHERE target_schema = :schema AND version = 'module_commerce_v1'"
                    ),
                    {"schema": ctx.schema_name},
                )
                .mappings()
                .first()
            )
        assert row is not None
        assert str(row["executed_by_role"]) == DB_OWNER_ROLE

        # Products endpoint now returns 200; inventory endpoint still returns 402
        assert client.get("/api/admin/products", headers=headers).status_code == 200
        assert client.get("/api/admin/inventory", headers=headers).status_code == 402

        # Now subscribe inventory -> succeeds!
        sub_inv = client.post("/api/admin/billing/modules/inventory/subscribe", headers=headers)
        assert sub_inv.status_code == 200, sub_inv.text
        assert client.get("/api/admin/inventory", headers=headers).status_code == 200

        # Cancelling commerce while inventory is active MUST fail 409!
        cancel_comm_fail = client.post(
            "/api/admin/billing/modules/commerce/cancel", headers=headers
        )
        assert cancel_comm_fail.status_code == 409, cancel_comm_fail.text
        assert "inventory" in cancel_comm_fail.text.lower()

        # Verify FORCE RLS on newly migrated commerce + inventory tables
        proof = client.get("/api/admin/isolation-proof", headers=headers)
        assert proof.status_code == 200
        assert proof.json()["layer_3_force_rls"]["passed"] is True

        # Independent HRM subscription works WITHOUT accounting (payroll runs without journal FK)
        sub_hrm = client.post("/api/admin/billing/modules/hrm/subscribe", headers=headers)
        assert sub_hrm.status_code == 200, sub_hrm.text
        emp_resp = client.post(
            "/api/admin/hrm/employees",
            headers=headers,
            json={
                "employee_code": "EMP-IND-1",
                "full_name": "Solo Staff",
                "email": "solo@example.test",
                "department": "Ops",
                "job_title": "Lead",
                "monthly_salary_cents": 200000,
            },
        )
        assert emp_resp.status_code == 201, emp_resp.text
        pr_resp = client.post(
            "/api/admin/hrm/payroll/run",
            headers=headers,
            json={"pay_month": "2026-06"},
        )
        assert pr_resp.status_code == 201, pr_resp.text
        assert pr_resp.json()["journal_entry_id"] is None


def test_platform_migrations_run_only_touches_control_public_schema(client: TestClient) -> None:
    platform_token = login_as(client, "platform@nexus.dev")
    platform_headers = {"Authorization": f"Bearer {platform_token}"}

    resp = client.post("/api/platform/migrations/run", headers=platform_headers)
    assert resp.status_code == 200, resp.text
    body: dict[str, Any] = resp.json()
    schemas = body["schemas"]
    assert len(schemas) == 1
    assert schemas[0]["target_schema"] == "public"
    assert body["tenant_migrations_managed_by"] == DB_OWNER_ROLE
    assert all(s["target_schema"] == "public" for s in schemas)


def test_update_plan_discount_recalculates_active_module_effective_prices(
    client: TestClient,
) -> None:
    assert client.get("/api/health/live").status_code == 200
    platform_token = login_as(client, "platform@nexus.dev")
    platform_headers = {"Authorization": f"Bearer {platform_token}"}

    with _ephemeral_company(plan_code="growth") as (ctx, owner_email, password):
        owner_token = login_as(client, owner_email, password)
        owner_headers = {"Authorization": f"Bearer {owner_token}", "X-Company-Slug": ctx.slug}

        sub_comm = client.post(
            "/api/admin/billing/modules/commerce/subscribe", headers=owner_headers
        )
        assert sub_comm.status_code == 200, sub_comm.text
        assert sub_comm.json()["effective_price_cents"] == 4165  # 15% off $49

        try:
            upd = client.patch(
                "/api/platform/plans/growth",
                headers=platform_headers,
                json={"module_discount_pct": 25},
            )
            assert upd.status_code == 200, upd.text
            assert upd.json()["module_discount_pct"] == 25

            with control_session() as conn:
                rows = (
                    conn.execute(
                        text(
                            "SELECT module_code, effective_price_cents "
                            "FROM public.company_module_subscriptions "
                            "WHERE company_id = :cid AND status = 'active'"
                        ),
                        {"cid": ctx.company_id},
                    )
                    .mappings()
                    .all()
                )
            prices = {str(r["module_code"]): int(r["effective_price_cents"]) for r in rows}
            assert prices["commerce"] == 3675  # 25% off $49 (4900 * 0.75)
            assert prices["blog"] == 0  # default free stays 0
        finally:
            restore = client.patch(
                "/api/platform/plans/growth",
                headers=platform_headers,
                json={"module_discount_pct": 15},
            )
            assert restore.status_code == 200, restore.text


def test_customer_portal_orders_and_lookups_on_core_blog_only_tenant(
    client: TestClient,
) -> None:
    assert client.get("/api/health/live").status_code == 200
    with _ephemeral_company(plan_code="starter") as (ctx, _owner_email, _password):
        cust_token = create_customer_portal_token(ctx.slug, "buyer@core-only.test")
        headers = {
            "Authorization": f"Bearer {cust_token}",
            "X-Company-Slug": ctx.slug,
        }

        orders_resp = client.get("/api/public/customer/orders", headers=headers)
        assert orders_resp.status_code == 200, orders_resp.text
        assert orders_resp.json() == []
        assert orders_resp.headers.get("x-total-count") == "0"

        lookups_resp = client.get("/api/public/customer/lookups", headers=headers)
        assert lookups_resp.status_code == 200, lookups_resp.text
        assert lookups_resp.json() == []
        assert lookups_resp.headers.get("x-total-count") == "0"
