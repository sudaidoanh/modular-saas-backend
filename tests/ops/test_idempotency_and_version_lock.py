from __future__ import annotations

from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from sqlalchemy import text

from app.platform.companies.infrastructure.repository import SqlAlchemyCompanyRepository
from app.shared_kernel.infrastructure.db.idempotency_repository import (
    SqlAlchemyIdempotencyRepository,
)
from app.shared_kernel.infrastructure.db.session import (
    company_session,
    control_session,
)
from app.shared_kernel.presentation.idempotency import _hash_payload
from tests.conftest import login_as


def _kuro_ctx():
    return SqlAlchemyCompanyRepository().get_active_company_by_slug("kuro-group")


def _volt_ctx():
    return SqlAlchemyCompanyRepository().get_active_company_by_slug("volt-labs")


def _cleanup_user(email: str) -> None:
    with control_session() as conn:
        conn.execute(
            text("DELETE FROM public.users WHERE lower(email) = lower(:email)"),
            {"email": email},
        )


def test_migration_0004_0005_and_25_forced_rls_tables(client: TestClient) -> None:
    platform_token = login_as(client, "platform@nexus.dev")
    platform_headers = {"Authorization": f"Bearer {platform_token}"}

    status_resp = client.get("/api/platform/migrations/status", headers=platform_headers)
    assert status_resp.status_code == 200, status_resp.text
    body = status_resp.json()
    assert body["latest_control_version"] == "0007_phase4c_messaging_and_support_kanban"
    assert body["latest_company_version"] == "0010_tenant_kanban_board"
    assert body["total_control_migrations"] == 7
    assert body["total_company_migrations"] == 10

    for email, slug in (("owner@kuro.dev", "kuro-group"), ("owner@volt.dev", "volt-labs")):
        token = login_as(client, email)
        headers = {"Authorization": f"Bearer {token}", "X-Company-Slug": slug}
        proof = client.get("/api/admin/isolation-proof", headers=headers)
        assert proof.status_code == 200, proof.text
        layer3 = proof.json()["layer_3_force_rls"]
        assert layer3["passed"] is True
        assert layer3["all_tables_forced"] is True
        tables = {t["table_name"]: t for t in layer3["tables"]}
        if slug == "kuro-group":
            assert len(tables) == 27
        else:
            assert len(tables) >= 10
        assert "idempotency_keys" in tables
        assert tables["idempotency_keys"]["rls_enabled"] is True
        assert tables["idempotency_keys"]["rls_forced"] is True
        assert "maintenance_access_requests" in tables
        assert tables["maintenance_access_requests"]["rls_enabled"] is True
        assert tables["maintenance_access_requests"]["rls_forced"] is True
        assert "tenant_messages" in tables
        assert tables["tenant_messages"]["rls_enabled"] is True
        assert tables["tenant_messages"]["rls_forced"] is True
        assert "kanban_tasks" in tables
        assert tables["kanban_tasks"]["rls_enabled"] is True
        assert tables["kanban_tasks"]["rls_forced"] is True
        assert "kanban_task_comments" in tables
        assert tables["kanban_task_comments"]["rls_enabled"] is True
        assert tables["kanban_task_comments"]["rls_forced"] is True

    # Verify control-plane additions (platform_idempotency_keys, version_lock, failed_attempts)
    with control_session() as conn:
        count = conn.execute(text("SELECT COUNT(*) FROM public.platform_idempotency_keys")).scalar()
        assert count is not None
        otp_col = conn.execute(
            text(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = 'customer_otp_codes' "
                "AND column_name = 'failed_attempts'"
            )
        ).first()
        assert otp_col is not None


def test_idempotency_key_replay_conflict_release_and_tenant_isolation(
    client: TestClient,
) -> None:
    kuro_token = login_as(client, "owner@kuro.dev")
    kuro_headers = {"Authorization": f"Bearer {kuro_token}", "X-Company-Slug": "kuro-group"}
    volt_token = login_as(client, "owner@volt.dev")
    volt_headers = {"Authorization": f"Bearer {volt_token}", "X-Company-Slug": "volt-labs"}
    platform_token = login_as(client, "platform@nexus.dev")
    platform_headers = {"Authorization": f"Bearer {platform_token}"}

    kuro_branches = [
        b
        for b in client.get("/api/admin/branches", headers=kuro_headers).json()
        if b.get("is_active", True)
    ]
    assert len(kuro_branches) >= 1
    hq_branch_id = kuro_branches[0]["id"]

    created_branch_ids: list[str] = []
    created_product_ids: list[str] = []
    created_category_ids: list[str] = []
    created_order_ids: list[str] = []
    created_employee_ids: list[str] = []
    created_blog_ids: list[str] = []
    created_lookup_ids: list[str] = []
    created_journal_ids: list[str] = []
    created_transfer_ids: list[str] = []
    temp_team_email = f"idem-team-{uuid4().hex[:8]}@kuro.dev"
    temp_team_user_id: str | None = None
    volt_branch_ids: list[str] = []
    idem_keys_kuro: list[str] = []
    idem_keys_volt: list[str] = []
    idem_keys_platform: list[str] = []

    try:
        # 1. Invalid Idempotency-Key length -> 422
        bad_key = client.post(
            "/api/admin/branches",
            headers={**kuro_headers, "Idempotency-Key": "ab"},
            json={"code": f"BK-{uuid4().hex[:4].upper()}", "name": "Short Key Branch"},
        )
        assert bad_key.status_code == 422, bad_key.text

        # 2. Failed request INSIDE handler (duplicate branch code -> 409) releases
        #    Idempotency-Key so subsequent valid request with the SAME key succeeds!
        release_key = f"idem-rel-{uuid4().hex[:10]}"
        idem_keys_kuro.append(release_key)
        hq_code = kuro_branches[0]["code"]
        fail_branch = client.post(
            "/api/admin/branches",
            headers={**kuro_headers, "Idempotency-Key": release_key},
            json={"code": hq_code, "name": "Duplicate HQ Attempt"},
        )
        assert fail_branch.status_code == 409, fail_branch.text

        branch_payload = {
            "code": f"IDB-{uuid4().hex[:4].upper()}",
            "name": "Idempotent Branch",
            "city": "Hanoi",
        }
        ok_branch = client.post(
            "/api/admin/branches",
            headers={**kuro_headers, "Idempotency-Key": release_key},
            json=branch_payload,
        )
        assert ok_branch.status_code == 201, ok_branch.text
        assert ok_branch.headers.get("Idempotency-Replayed") is None
        branch2_id = ok_branch.json()["id"]
        created_branch_ids.append(branch2_id)

        # Replay same key + same payload -> identical response + Idempotency-Replayed: true
        replayed_branch = client.post(
            "/api/admin/branches",
            headers={**kuro_headers, "Idempotency-Key": release_key},
            json=branch_payload,
        )
        assert replayed_branch.status_code == 201, replayed_branch.text
        assert replayed_branch.headers.get("Idempotency-Replayed") == "true"
        assert replayed_branch.json()["id"] == branch2_id

        # Same key + different payload -> 409 Conflict
        conflict_branch = client.post(
            "/api/admin/branches",
            headers={**kuro_headers, "Idempotency-Key": release_key},
            json={**branch_payload, "name": "Mutated Branch Name"},
        )
        assert conflict_branch.status_code == 409, conflict_branch.text

        # Same key + different endpoint path -> 409 Conflict
        cross_path_conflict = client.post(
            "/api/admin/categories",
            headers={**kuro_headers, "Idempotency-Key": release_key},
            json={"name": "Cross Path Cat", "slug": f"xp-cat-{uuid4().hex[:6]}"},
        )
        assert cross_path_conflict.status_code == 409, cross_path_conflict.text

        # In-progress (status == "processing") with matching key/method/path/hash -> 409 Conflict
        in_prog_key = f"idem-prog-{uuid4().hex[:10]}"
        idem_keys_kuro.append(in_prog_key)
        in_prog_payload = {
            "code": f"IPB-{uuid4().hex[:4].upper()}",
            "name": "In Progress Branch",
            "city": "",
            "address": "",
            "description": "",
            "manager_name": "",
            "is_headquarters": False,
            "translations": {},
        }
        idem_repo = SqlAlchemyIdempotencyRepository()
        state, _, _ = idem_repo.begin_request(
            in_prog_key,
            "POST",
            "/api/admin/branches",
            _hash_payload(in_prog_payload),
            ctx=_kuro_ctx(),
        )
        assert state == "acquired"
        try:
            in_prog_resp = client.post(
                "/api/admin/branches",
                headers={**kuro_headers, "Idempotency-Key": in_prog_key},
                json=in_prog_payload,
            )
            assert in_prog_resp.status_code == 409, in_prog_resp.text
            assert "in progress" in in_prog_resp.json()["detail"].lower()
        finally:
            idem_repo.abort_request(in_prog_key, ctx=_kuro_ctx())

        # Cross-tenant isolation: volt-labs can use the EXACT same Idempotency-Key without conflict
        idem_keys_volt.append(release_key)
        volt_branch = client.post(
            "/api/admin/branches",
            headers={**volt_headers, "Idempotency-Key": release_key},
            json={"code": f"VDB-{uuid4().hex[:4].upper()}", "name": "Volt Same Key Branch"},
        )
        assert volt_branch.status_code == 201, volt_branch.text
        assert volt_branch.headers.get("Idempotency-Replayed") is None
        volt_branch_ids.append(volt_branch.json()["id"])

        # 3. Category & Product idempotency + Checkout order replay (stock decremented once!)
        cat_key = f"idem-cat-{uuid4().hex[:10]}"
        idem_keys_kuro.append(cat_key)
        cat_payload = {"name": "Idem Cat", "slug": f"idem-cat-{uuid4().hex[:6]}"}
        c1 = client.post(
            "/api/admin/categories",
            headers={**kuro_headers, "Idempotency-Key": cat_key},
            json=cat_payload,
        )
        assert c1.status_code == 201, c1.text
        created_category_ids.append(c1.json()["id"])
        c2 = client.post(
            "/api/admin/categories",
            headers={**kuro_headers, "Idempotency-Key": cat_key},
            json=cat_payload,
        )
        assert c2.status_code == 201
        assert c2.headers.get("Idempotency-Replayed") == "true"
        assert c2.json()["id"] == c1.json()["id"]

        prod_key = f"idem-prod-{uuid4().hex[:10]}"
        idem_keys_kuro.append(prod_key)
        prod_payload = {
            "sku": f"IDSKU-{uuid4().hex[:6].upper()}",
            "name": "Idempotent Widget",
            "branch_id": hq_branch_id,
            "category_id": c1.json()["id"],
            "price_cents": 5000,
            "stock_qty": 10,
        }
        p1 = client.post(
            "/api/admin/products",
            headers={**kuro_headers, "Idempotency-Key": prod_key},
            json=prod_payload,
        )
        assert p1.status_code == 201, p1.text
        prod_id = p1.json()["id"]
        created_product_ids.append(prod_id)
        p2 = client.post(
            "/api/admin/products",
            headers={**kuro_headers, "Idempotency-Key": prod_key},
            json=prod_payload,
        )
        assert p2.status_code == 201
        assert p2.headers.get("Idempotency-Replayed") == "true"
        assert p2.json()["id"] == prod_id

        # Order checkout replay: qty=3 deducted ONCE (10 -> 7), never twice!
        order_key = f"idem-ord-{uuid4().hex[:10]}"
        idem_keys_kuro.append(order_key)
        order_payload = {
            "branch_id": hq_branch_id,
            "customer_name": "Idem Buyer",
            "customer_email": "idem-buyer@example.com",
            "items": [{"product_id": prod_id, "quantity": 3}],
        }
        o1 = client.post(
            "/api/storefront/orders",
            headers={"X-Company-Slug": "kuro-group", "Idempotency-Key": order_key},
            json=order_payload,
        )
        assert o1.status_code == 201, o1.text
        order_id = o1.json()["order_id"]
        created_order_ids.append(order_id)

        o2 = client.post(
            "/api/storefront/orders",
            headers={"X-Company-Slug": "kuro-group", "Idempotency-Key": order_key},
            json=order_payload,
        )
        assert o2.status_code == 201, o2.text
        assert o2.headers.get("Idempotency-Replayed") == "true"
        assert o2.json()["order_id"] == order_id

        prod_after = client.get(f"/api/admin/products/{prod_id}", headers=kuro_headers)
        assert prod_after.status_code == 200, prod_after.text
        assert prod_after.json()["stock_qty"] == 7

        # 4. Stock transfer replay (only 2 units moved, not 4)
        xfer_key = f"idem-xfer-{uuid4().hex[:10]}"
        idem_keys_kuro.append(xfer_key)
        xfer_payload = {
            "product_id": prod_id,
            "from_branch_id": hq_branch_id,
            "to_branch_id": branch2_id,
            "quantity": 2,
            "notes": "Idempotent transfer",
        }
        x1 = client.post(
            "/api/admin/inventory/transfers",
            headers={**kuro_headers, "Idempotency-Key": xfer_key},
            json=xfer_payload,
        )
        assert x1.status_code == 201, x1.text
        created_transfer_ids.append(x1.json()["id"])
        x2 = client.post(
            "/api/admin/inventory/transfers",
            headers={**kuro_headers, "Idempotency-Key": xfer_key},
            json=xfer_payload,
        )
        assert x2.status_code == 201
        assert x2.headers.get("Idempotency-Replayed") == "true"
        assert x2.json()["id"] == x1.json()["id"]

        # 5. Accounting manual journal replay (zero duplicate journals)
        journal_key = f"idem-jrn-{uuid4().hex[:10]}"
        idem_keys_kuro.append(journal_key)
        journal_payload = {
            "branch_id": hq_branch_id,
            "description": "Idempotent journal entry",
            "lines": [
                {"account_code": "1120", "debit_cents": 1000, "credit_cents": 0},
                {"account_code": "4100", "debit_cents": 0, "credit_cents": 1000},
            ],
        }
        j1 = client.post(
            "/api/admin/accounting/journals",
            headers={**kuro_headers, "Idempotency-Key": journal_key},
            json=journal_payload,
        )
        assert j1.status_code == 201, j1.text
        created_journal_ids.append(j1.json()["id"])
        j2 = client.post(
            "/api/admin/accounting/journals",
            headers={**kuro_headers, "Idempotency-Key": journal_key},
            json=journal_payload,
        )
        assert j2.status_code == 201
        assert j2.headers.get("Idempotency-Replayed") == "true"
        assert j2.json()["id"] == j1.json()["id"]

        # 6. HRM employee, Blog, Lookup, Team invite idempotency replay
        emp_key = f"idem-emp-{uuid4().hex[:10]}"
        idem_keys_kuro.append(emp_key)
        emp_payload = {
            "branch_id": hq_branch_id,
            "employee_code": f"IE-{uuid4().hex[:6].upper()}",
            "full_name": "Idem Staff",
            "email": f"idem-staff-{uuid4().hex[:6]}@kuro.dev",
            "department": "Ops",
            "job_title": "Engineer",
            "monthly_salary_cents": 150000,
        }
        e1 = client.post(
            "/api/admin/hrm/employees",
            headers={**kuro_headers, "Idempotency-Key": emp_key},
            json=emp_payload,
        )
        assert e1.status_code == 201, e1.text
        created_employee_ids.append(e1.json()["id"])
        e2 = client.post(
            "/api/admin/hrm/employees",
            headers={**kuro_headers, "Idempotency-Key": emp_key},
            json=emp_payload,
        )
        assert e2.status_code == 201
        assert e2.headers.get("Idempotency-Replayed") == "true"
        assert e2.json()["id"] == e1.json()["id"]

        blog_key = f"idem-blog-{uuid4().hex[:10]}"
        idem_keys_kuro.append(blog_key)
        blog_payload = {
            "slug": f"idem-post-{uuid4().hex[:6]}",
            "title": "Idempotent Blog Post",
            "excerpt": "Summary",
            "content_md": "# Body",
        }
        b1 = client.post(
            "/api/admin/blog",
            headers={**kuro_headers, "Idempotency-Key": blog_key},
            json=blog_payload,
        )
        assert b1.status_code == 201, b1.text
        created_blog_ids.append(b1.json()["id"])
        b2 = client.post(
            "/api/admin/blog",
            headers={**kuro_headers, "Idempotency-Key": blog_key},
            json=blog_payload,
        )
        assert b2.status_code == 201
        assert b2.headers.get("Idempotency-Replayed") == "true"
        assert b2.json()["id"] == b1.json()["id"]

        lk_key = f"idem-lk-{uuid4().hex[:10]}"
        idem_keys_kuro.append(lk_key)
        lk_payload = {
            "record_code": f"ILK-{uuid4().hex[:6].upper()}",
            "category": "cert",
            "subject_name": "Idem Subject",
            "summary": "Verified",
        }
        l1 = client.post(
            "/api/admin/lookup/records",
            headers={**kuro_headers, "Idempotency-Key": lk_key},
            json=lk_payload,
        )
        assert l1.status_code == 201, l1.text
        created_lookup_ids.append(l1.json()["id"])
        l2 = client.post(
            "/api/admin/lookup/records",
            headers={**kuro_headers, "Idempotency-Key": lk_key},
            json=lk_payload,
        )
        assert l2.status_code == 201
        assert l2.headers.get("Idempotency-Replayed") == "true"
        assert l2.json()["id"] == l1.json()["id"]

        team_key = f"idem-team-{uuid4().hex[:10]}"
        idem_keys_kuro.append(team_key)
        team_payload = {
            "email": temp_team_email,
            "full_name": "Idem Member",
            "password": "TempPassword123!",
            "role": "seller",
            "branch_id": hq_branch_id,
        }
        t1 = client.post(
            "/api/admin/team",
            headers={**kuro_headers, "Idempotency-Key": team_key},
            json=team_payload,
        )
        assert t1.status_code == 201, t1.text
        temp_team_user_id = t1.json()["user_id"]
        t2 = client.post(
            "/api/admin/team",
            headers={**kuro_headers, "Idempotency-Key": team_key},
            json=team_payload,
        )
        assert t2.status_code == 201
        assert t2.headers.get("Idempotency-Replayed") == "true"
        assert t2.json()["user_id"] == temp_team_user_id

        # 7. Platform-scoped idempotency key (billing close-month) & Company billing close-month
        plat_key = f"idem-plat-{uuid4().hex[:10]}"
        idem_keys_platform.append(plat_key)
        pc1 = client.post(
            "/api/platform/billing/close-month",
            headers={**platform_headers, "Idempotency-Key": plat_key},
            json={"billing_month": "2024-01"},
        )
        assert pc1.status_code == 200, pc1.text
        pc2 = client.post(
            "/api/platform/billing/close-month",
            headers={**platform_headers, "Idempotency-Key": plat_key},
            json={"billing_month": "2024-01"},
        )
        assert pc2.status_code == 200
        assert pc2.headers.get("Idempotency-Replayed") == "true"
        assert pc2.json() == pc1.json()
        pc_conflict = client.post(
            "/api/platform/billing/close-month",
            headers={**platform_headers, "Idempotency-Key": plat_key},
            json={"billing_month": "2024-02"},
        )
        assert pc_conflict.status_code == 409, pc_conflict.text

        comp_bill_key = f"idem-cbill-{uuid4().hex[:10]}"
        idem_keys_kuro.append(comp_bill_key)
        cb1 = client.post(
            "/api/admin/billing/close-month",
            headers={**kuro_headers, "Idempotency-Key": comp_bill_key},
            json={"billing_month": "2024-01"},
        )
        assert cb1.status_code == 200, cb1.text
        cb2 = client.post(
            "/api/admin/billing/close-month",
            headers={**kuro_headers, "Idempotency-Key": comp_bill_key},
            json={"billing_month": "2024-01"},
        )
        assert cb2.status_code == 200
        assert cb2.headers.get("Idempotency-Replayed") == "true"
        assert cb2.json() == cb1.json()
    finally:
        if temp_team_user_id:
            client.delete(f"/api/admin/team/{temp_team_user_id}", headers=kuro_headers)
        _cleanup_user(temp_team_email)

        kuro_ctx = _kuro_ctx()
        with company_session(kuro_ctx) as conn:
            for tid in created_transfer_ids:
                conn.execute(text("DELETE FROM stock_transfers WHERE id = :id"), {"id": UUID(tid)})
            for oid in created_order_ids:
                conn.execute(text("DELETE FROM orders WHERE id = :id"), {"id": UUID(oid)})
            for pid in created_product_ids:
                conn.execute(text("DELETE FROM products WHERE id = :id"), {"id": UUID(pid)})
            for cid in created_category_ids:
                conn.execute(text("DELETE FROM categories WHERE id = :id"), {"id": UUID(cid)})
            for jid in created_journal_ids:
                conn.execute(text("DELETE FROM journal_entries WHERE id = :id"), {"id": UUID(jid)})
            for eid in created_employee_ids:
                conn.execute(text("DELETE FROM employees WHERE id = :id"), {"id": UUID(eid)})
            for bid in created_blog_ids:
                conn.execute(text("DELETE FROM blog_posts WHERE id = :id"), {"id": UUID(bid)})
            for lid in created_lookup_ids:
                conn.execute(text("DELETE FROM lookup_records WHERE id = :id"), {"id": UUID(lid)})
            for bid in created_branch_ids:
                conn.execute(text("DELETE FROM branches WHERE id = :id"), {"id": UUID(bid)})
            for key in idem_keys_kuro:
                conn.execute(
                    text("DELETE FROM idempotency_keys WHERE idempotency_key = :k"),
                    {"k": key},
                )

        volt_ctx = _volt_ctx()
        with company_session(volt_ctx) as conn:
            for bid in volt_branch_ids:
                conn.execute(text("DELETE FROM branches WHERE id = :id"), {"id": UUID(bid)})
            for key in idem_keys_volt:
                conn.execute(
                    text("DELETE FROM idempotency_keys WHERE idempotency_key = :k"),
                    {"k": key},
                )

        with control_session() as conn:
            for key in idem_keys_platform:
                conn.execute(
                    text("DELETE FROM public.platform_idempotency_keys WHERE idempotency_key = :k"),
                    {"k": key},
                )
            conn.execute(
                text(
                    "DELETE FROM public.monthly_commission_invoices "
                    "WHERE billing_month = '2024-01' AND status = 'issued' "
                    "AND gross_sales_cents = 0"
                )
            )


def test_version_lock_optimistic_concurrency_across_all_mutable_entities(
    client: TestClient,
) -> None:
    owner_token = login_as(client, "owner@kuro.dev")
    owner_headers = {"Authorization": f"Bearer {owner_token}", "X-Company-Slug": "kuro-group"}
    platform_token = login_as(client, "platform@nexus.dev")
    platform_headers = {"Authorization": f"Bearer {platform_token}"}

    branches = [
        b
        for b in client.get("/api/admin/branches", headers=owner_headers).json()
        if b.get("is_active", True)
    ]
    hq_branch_id = branches[0]["id"]

    created_branch_id: str | None = None
    created_cat_id: str | None = None
    created_prod_id: str | None = None
    created_order_id: str | None = None
    created_emp_id: str | None = None
    created_blog_id: str | None = None
    created_lookup_id: str | None = None

    original_layout = client.get("/api/admin/layout", headers=owner_headers).json()
    layout_payload = {
        "brand_name": original_layout["brand_name"],
        "tagline": original_layout["tagline"],
        "accent_color": original_layout["accent_color"],
        "surface_theme": original_layout["surface_theme"],
        "seo_title": original_layout["seo_title"],
        "seo_description": original_layout["seo_description"],
        "seo_keywords": original_layout["seo_keywords"],
        "header_menu": original_layout["header_menu"],
        "homepage_blocks": original_layout["homepage_blocks"],
        "sidebar_items": original_layout["sidebar_items"],
        "dashboard_panels": original_layout["dashboard_panels"],
    }
    overview = client.get("/api/platform/overview", headers=platform_headers).json()
    volt_company = next(c for c in overview["companies"] if c["slug"] == "volt-labs")
    starter_plan = next(p for p in overview["plans"] if p["code"] == "starter")

    try:
        # 1. Branch OCC: 1 -> 2, stale 1 -> 409, fresh 2 -> 3
        br = client.post(
            "/api/admin/branches",
            headers=owner_headers,
            json={"code": f"OCC-{uuid4().hex[:4].upper()}", "name": "OCC Branch"},
        )
        assert br.status_code == 201, br.text
        created_branch_id = br.json()["id"]
        assert br.json()["version_lock"] == 1

        br_u1 = client.patch(
            f"/api/admin/branches/{created_branch_id}",
            headers=owner_headers,
            json={"name": "OCC Branch v2", "version_lock": 1},
        )
        assert br_u1.status_code == 200, br_u1.text
        assert br_u1.json()["version_lock"] == 2

        br_stale = client.patch(
            f"/api/admin/branches/{created_branch_id}",
            headers=owner_headers,
            json={"name": "OCC Stale", "version_lock": 1},
        )
        assert br_stale.status_code == 409, br_stale.text
        assert "Stale record version" in br_stale.json()["detail"]

        br_u2 = client.patch(
            f"/api/admin/branches/{created_branch_id}",
            headers=owner_headers,
            json={"name": "OCC Branch v3", "version_lock": 2},
        )
        assert br_u2.status_code == 200, br_u2.text
        assert br_u2.json()["version_lock"] == 3

        # 2. Category OCC
        cat = client.post(
            "/api/admin/categories",
            headers=owner_headers,
            json={"name": "OCC Cat", "slug": f"occ-cat-{uuid4().hex[:6]}"},
        )
        assert cat.status_code == 201, cat.text
        created_cat_id = cat.json()["id"]
        assert cat.json()["version_lock"] == 1

        cat_u1 = client.patch(
            f"/api/admin/categories/{created_cat_id}",
            headers=owner_headers,
            json={"name": "OCC Cat v2", "version_lock": 1},
        )
        assert cat_u1.status_code == 200
        assert cat_u1.json()["version_lock"] == 2
        assert (
            client.patch(
                f"/api/admin/categories/{created_cat_id}",
                headers=owner_headers,
                json={"name": "Stale", "version_lock": 1},
            ).status_code
            == 409
        )
        cat_u2 = client.patch(
            f"/api/admin/categories/{created_cat_id}",
            headers=owner_headers,
            json={"name": "OCC Cat v3", "version_lock": 2},
        )
        assert cat_u2.status_code == 200
        assert cat_u2.json()["version_lock"] == 3

        # 3. Product OCC
        prod = client.post(
            "/api/admin/products",
            headers=owner_headers,
            json={
                "sku": f"OCC-{uuid4().hex[:6].upper()}",
                "name": "OCC Product",
                "branch_id": hq_branch_id,
                "category_id": created_cat_id,
                "price_cents": 2000,
                "stock_qty": 10,
            },
        )
        assert prod.status_code == 201, prod.text
        created_prod_id = prod.json()["id"]
        assert prod.json()["version_lock"] == 1

        p_u1 = client.patch(
            f"/api/admin/products/{created_prod_id}",
            headers=owner_headers,
            json={"name": "OCC Product v2", "version_lock": 1},
        )
        assert p_u1.status_code == 200
        assert p_u1.json()["version_lock"] == 2
        assert (
            client.patch(
                f"/api/admin/products/{created_prod_id}",
                headers=owner_headers,
                json={"name": "Stale", "version_lock": 1},
            ).status_code
            == 409
        )
        p_u2 = client.patch(
            f"/api/admin/products/{created_prod_id}",
            headers=owner_headers,
            json={"name": "OCC Product v3", "version_lock": 2},
        )
        assert p_u2.status_code == 200
        assert p_u2.json()["version_lock"] == 3

        # 4. Order OCC
        order = client.post(
            "/api/storefront/orders",
            headers={"X-Company-Slug": "kuro-group"},
            json={
                "branch_id": hq_branch_id,
                "customer_name": "OCC Buyer",
                "customer_email": "occ@example.com",
                "items": [{"product_id": created_prod_id, "quantity": 1}],
            },
        )
        assert order.status_code == 201, order.text
        created_order_id = order.json()["order_id"]
        assert order.json()["version_lock"] == 1

        o_u1 = client.patch(
            f"/api/admin/orders/{created_order_id}/status",
            headers=owner_headers,
            json={"status": "processing", "notes": "v2", "version_lock": 1},
        )
        assert o_u1.status_code == 200, o_u1.text
        assert o_u1.json()["version_lock"] == 2
        assert (
            client.patch(
                f"/api/admin/orders/{created_order_id}/status",
                headers=owner_headers,
                json={"status": "shipped", "version_lock": 1},
            ).status_code
            == 409
        )
        o_u2 = client.patch(
            f"/api/admin/orders/{created_order_id}/status",
            headers=owner_headers,
            json={"status": "shipped", "version_lock": 2},
        )
        assert o_u2.status_code == 200
        assert o_u2.json()["version_lock"] == 3

        # 5. Employee OCC
        emp = client.post(
            "/api/admin/hrm/employees",
            headers=owner_headers,
            json={
                "branch_id": hq_branch_id,
                "employee_code": f"OE-{uuid4().hex[:6].upper()}",
                "full_name": "OCC Employee",
                "email": f"occ-emp-{uuid4().hex[:6]}@kuro.dev",
                "department": "Engineering",
                "job_title": "Dev",
                "monthly_salary_cents": 100000,
            },
        )
        assert emp.status_code == 201, emp.text
        created_emp_id = emp.json()["id"]
        assert emp.json()["version_lock"] == 1

        e_u1 = client.patch(
            f"/api/admin/hrm/employees/{created_emp_id}",
            headers=owner_headers,
            json={"job_title": "Senior Dev", "version_lock": 1},
        )
        assert e_u1.status_code == 200
        assert e_u1.json()["version_lock"] == 2
        assert (
            client.patch(
                f"/api/admin/hrm/employees/{created_emp_id}",
                headers=owner_headers,
                json={"job_title": "Stale", "version_lock": 1},
            ).status_code
            == 409
        )
        e_u2 = client.patch(
            f"/api/admin/hrm/employees/{created_emp_id}",
            headers=owner_headers,
            json={"job_title": "Staff Dev", "version_lock": 2},
        )
        assert e_u2.status_code == 200
        assert e_u2.json()["version_lock"] == 3

        # 6. Blog Post OCC
        blog = client.post(
            "/api/admin/blog",
            headers=owner_headers,
            json={"slug": f"occ-blog-{uuid4().hex[:6]}", "title": "OCC Blog"},
        )
        assert blog.status_code == 201, blog.text
        created_blog_id = blog.json()["id"]
        assert blog.json()["version_lock"] == 1

        b_u1 = client.patch(
            f"/api/admin/blog/{created_blog_id}",
            headers=owner_headers,
            json={"title": "OCC Blog v2", "version_lock": 1},
        )
        assert b_u1.status_code == 200
        assert b_u1.json()["version_lock"] == 2
        assert (
            client.patch(
                f"/api/admin/blog/{created_blog_id}",
                headers=owner_headers,
                json={"title": "Stale Title", "version_lock": 1},
            ).status_code
            == 409
        )
        b_u2 = client.patch(
            f"/api/admin/blog/{created_blog_id}",
            headers=owner_headers,
            json={"title": "OCC Blog v3", "version_lock": 2},
        )
        assert b_u2.status_code == 200
        assert b_u2.json()["version_lock"] == 3

        # 7. Lookup Record OCC
        lk = client.post(
            "/api/admin/lookup/records",
            headers=owner_headers,
            json={
                "record_code": f"OLK-{uuid4().hex[:6].upper()}",
                "category": "license",
                "subject_name": "OCC Subject",
            },
        )
        assert lk.status_code == 201, lk.text
        created_lookup_id = lk.json()["id"]
        assert lk.json()["version_lock"] == 1

        l_u1 = client.patch(
            f"/api/admin/lookup/records/{created_lookup_id}",
            headers=owner_headers,
            json={"subject_name": "OCC Subject v2", "version_lock": 1},
        )
        assert l_u1.status_code == 200
        assert l_u1.json()["version_lock"] == 2
        assert (
            client.patch(
                f"/api/admin/lookup/records/{created_lookup_id}",
                headers=owner_headers,
                json={"subject_name": "Stale Subject", "version_lock": 1},
            ).status_code
            == 409
        )
        l_u2 = client.patch(
            f"/api/admin/lookup/records/{created_lookup_id}",
            headers=owner_headers,
            json={"subject_name": "OCC Subject v3", "version_lock": 2},
        )
        assert l_u2.status_code == 200
        assert l_u2.json()["version_lock"] == 3

        # 8. Workspace UI Config OCC
        v0 = int(original_layout["version_lock"])
        w_u1 = client.put(
            "/api/admin/layout",
            headers=owner_headers,
            json={**layout_payload, "tagline": "OCC Tagline v1", "version_lock": v0},
        )
        assert w_u1.status_code == 200, w_u1.text
        assert w_u1.json()["version_lock"] == v0 + 1
        assert (
            client.put(
                "/api/admin/layout",
                headers=owner_headers,
                json={**layout_payload, "tagline": "Stale", "version_lock": v0},
            ).status_code
            == 409
        )
        w_u2 = client.put(
            "/api/admin/layout",
            headers=owner_headers,
            json={**layout_payload, "version_lock": v0 + 1},
        )
        assert w_u2.status_code == 200
        assert w_u2.json()["version_lock"] == v0 + 2

        # 9. Control-plane Company Status OCC
        comp_v0 = int(volt_company["version_lock"])
        c_u1 = client.patch(
            f"/api/platform/companies/{volt_company['id']}/status",
            headers=platform_headers,
            json={"status": "suspended", "version_lock": comp_v0},
        )
        assert c_u1.status_code == 200, c_u1.text
        assert c_u1.json()["version_lock"] == comp_v0 + 1
        assert (
            client.patch(
                f"/api/platform/companies/{volt_company['id']}/status",
                headers=platform_headers,
                json={"status": "active", "version_lock": comp_v0},
            ).status_code
            == 409
        )
        c_u2 = client.patch(
            f"/api/platform/companies/{volt_company['id']}/status",
            headers=platform_headers,
            json={"status": "active", "version_lock": comp_v0 + 1},
        )
        assert c_u2.status_code == 200
        assert c_u2.json()["version_lock"] == comp_v0 + 2

        # 10. Control-plane Plan OCC
        plan_v0 = int(starter_plan["version_lock"])
        pl_u1 = client.patch(
            "/api/platform/plans/starter",
            headers=platform_headers,
            json={"description": "Starter OCC v1", "version_lock": plan_v0},
        )
        assert pl_u1.status_code == 200, pl_u1.text
        assert pl_u1.json()["version_lock"] == plan_v0 + 1
        assert (
            client.patch(
                "/api/platform/plans/starter",
                headers=platform_headers,
                json={"description": "Stale Plan", "version_lock": plan_v0},
            ).status_code
            == 409
        )
        pl_u2 = client.patch(
            "/api/platform/plans/starter",
            headers=platform_headers,
            json={"description": starter_plan["description"], "version_lock": plan_v0 + 1},
        )
        assert pl_u2.status_code == 200
        assert pl_u2.json()["version_lock"] == plan_v0 + 2
    finally:
        # Ensure workspace layout, volt-labs & starter plan are always restored
        client.put(
            "/api/admin/layout",
            headers=owner_headers,
            json=layout_payload,
        )
        client.patch(
            f"/api/platform/companies/{volt_company['id']}/status",
            headers=platform_headers,
            json={"status": "active"},
        )
        client.patch(
            "/api/platform/plans/starter",
            headers=platform_headers,
            json={"description": starter_plan["description"]},
        )
        with company_session(_kuro_ctx()) as conn:
            if created_order_id:
                conn.execute(
                    text("DELETE FROM orders WHERE id = :id"), {"id": UUID(created_order_id)}
                )
            if created_prod_id:
                conn.execute(
                    text("DELETE FROM products WHERE id = :id"), {"id": UUID(created_prod_id)}
                )
            if created_cat_id:
                conn.execute(
                    text("DELETE FROM categories WHERE id = :id"), {"id": UUID(created_cat_id)}
                )
            if created_emp_id:
                conn.execute(
                    text("DELETE FROM employees WHERE id = :id"), {"id": UUID(created_emp_id)}
                )
            if created_blog_id:
                conn.execute(
                    text("DELETE FROM blog_posts WHERE id = :id"), {"id": UUID(created_blog_id)}
                )
            if created_lookup_id:
                conn.execute(
                    text("DELETE FROM lookup_records WHERE id = :id"),
                    {"id": UUID(created_lookup_id)},
                )
            if created_branch_id:
                conn.execute(
                    text("DELETE FROM branches WHERE id = :id"), {"id": UUID(created_branch_id)}
                )


def test_single_record_detail_endpoints_rbac_isolation_and_branch_scope(
    client: TestClient,
) -> None:
    kuro_token = login_as(client, "owner@kuro.dev")
    kuro_headers = {"Authorization": f"Bearer {kuro_token}", "X-Company-Slug": "kuro-group"}
    volt_token = login_as(client, "owner@volt.dev")
    volt_headers = {"Authorization": f"Bearer {volt_token}", "X-Company-Slug": "volt-labs"}

    branches = [
        b
        for b in client.get("/api/admin/branches", headers=kuro_headers).json()
        if b.get("is_active", True)
    ]
    branch_a_id = branches[0]["id"]

    # Create a second branch B for branch-scope IDOR checks
    br_b = client.post(
        "/api/admin/branches",
        headers=kuro_headers,
        json={"code": f"DET-{uuid4().hex[:4].upper()}", "name": "Detail Branch B"},
    )
    assert br_b.status_code == 201, br_b.text
    branch_b_id = br_b.json()["id"]

    bm_email = f"detail-bm-{uuid4().hex[:8]}@kuro.dev"
    bm_password = "TempPassword123!"
    bm_user_id: str | None = None
    cat_id: str | None = None
    prod_b_id: str | None = None
    order_b_id: str | None = None
    emp_b_id: str | None = None
    blog_id: str | None = None
    lookup_id: str | None = None

    try:
        invited = client.post(
            "/api/admin/team",
            headers=kuro_headers,
            json={
                "email": bm_email,
                "full_name": "Detail Branch A Manager",
                "password": bm_password,
                "role": "branch_manager",
                "branch_id": branch_a_id,
            },
        )
        assert invited.status_code == 201, invited.text
        bm_user_id = invited.json()["user_id"]
        bm_token = login_as(client, bm_email, bm_password)
        bm_headers = {"Authorization": f"Bearer {bm_token}", "X-Company-Slug": "kuro-group"}

        # Create resources in Branch B
        cat_resp = client.post(
            "/api/admin/categories",
            headers=kuro_headers,
            json={"name": "Detail Cat", "slug": f"det-cat-{uuid4().hex[:6]}"},
        )
        assert cat_resp.status_code == 201
        cat_id = cat_resp.json()["id"]

        prod_resp = client.post(
            "/api/admin/products",
            headers=kuro_headers,
            json={
                "sku": f"DET-{uuid4().hex[:6].upper()}",
                "name": "Branch B Product",
                "branch_id": branch_b_id,
                "category_id": cat_id,
                "price_cents": 3000,
                "stock_qty": 8,
            },
        )
        assert prod_resp.status_code == 201
        prod_b_id = prod_resp.json()["id"]

        order_resp = client.post(
            "/api/storefront/orders",
            headers={"X-Company-Slug": "kuro-group"},
            json={
                "branch_id": branch_b_id,
                "customer_name": "Detail Buyer",
                "customer_email": "detail@example.com",
                "items": [{"product_id": prod_b_id, "quantity": 2}],
            },
        )
        assert order_resp.status_code == 201
        order_b_id = order_resp.json()["order_id"]

        emp_resp = client.post(
            "/api/admin/hrm/employees",
            headers=kuro_headers,
            json={
                "branch_id": branch_b_id,
                "employee_code": f"DE-{uuid4().hex[:6].upper()}",
                "full_name": "Branch B Staff",
                "email": f"det-emp-{uuid4().hex[:6]}@kuro.dev",
                "department": "Sales",
                "job_title": "Rep",
                "monthly_salary_cents": 90000,
            },
        )
        assert emp_resp.status_code == 201
        emp_b_id = emp_resp.json()["id"]

        blog_resp = client.post(
            "/api/admin/blog",
            headers=kuro_headers,
            json={"slug": f"det-blog-{uuid4().hex[:6]}", "title": "Detail Post"},
        )
        assert blog_resp.status_code == 201
        blog_id = blog_resp.json()["id"]

        lk_resp = client.post(
            "/api/admin/lookup/records",
            headers=kuro_headers,
            json={
                "record_code": f"DLK-{uuid4().hex[:6].upper()}",
                "category": "cert",
                "subject_name": "Detail Subject",
            },
        )
        assert lk_resp.status_code == 201
        lookup_id = lk_resp.json()["id"]

        missing_id = str(uuid4())

        # 1. GET /api/admin/branches/{branch_id}
        g_br = client.get(f"/api/admin/branches/{branch_b_id}", headers=kuro_headers)
        assert g_br.status_code == 200, g_br.text
        assert g_br.json()["id"] == branch_b_id
        assert g_br.json()["version_lock"] >= 1
        assert (
            client.get(f"/api/admin/branches/{missing_id}", headers=kuro_headers).status_code == 404
        )
        assert (
            client.get(f"/api/admin/branches/{branch_b_id}", headers=volt_headers).status_code
            == 404
        )
        assert (
            client.get(f"/api/admin/branches/{branch_b_id}", headers=bm_headers).status_code == 403
        )
        assert (
            client.get(f"/api/admin/branches/{branch_a_id}", headers=bm_headers).status_code == 200
        )

        # 2. GET /api/admin/team/{member_id}
        g_tm = client.get(f"/api/admin/team/{bm_user_id}", headers=kuro_headers)
        assert g_tm.status_code == 200, g_tm.text
        assert g_tm.json()["user_id"] == bm_user_id
        assert g_tm.json()["email"] == bm_email
        assert client.get(f"/api/admin/team/{missing_id}", headers=kuro_headers).status_code == 404
        assert client.get(f"/api/admin/team/{bm_user_id}", headers=volt_headers).status_code == 404
        assert client.get(f"/api/admin/team/{bm_user_id}", headers=bm_headers).status_code == 403

        # 3. GET /api/admin/categories/{category_id}
        g_cat = client.get(f"/api/admin/categories/{cat_id}", headers=kuro_headers)
        assert g_cat.status_code == 200, g_cat.text
        assert g_cat.json()["id"] == cat_id
        assert g_cat.json()["version_lock"] >= 1
        assert (
            client.get(f"/api/admin/categories/{missing_id}", headers=kuro_headers).status_code
            == 404
        )
        assert (
            client.get(f"/api/admin/categories/{cat_id}", headers=volt_headers).status_code == 404
        )

        # 4. GET /api/admin/products/{product_id}
        g_pr = client.get(f"/api/admin/products/{prod_b_id}", headers=kuro_headers)
        assert g_pr.status_code == 200, g_pr.text
        assert g_pr.json()["id"] == prod_b_id
        assert g_pr.json()["version_lock"] >= 1
        assert (
            client.get(f"/api/admin/products/{missing_id}", headers=kuro_headers).status_code == 404
        )
        assert (
            client.get(f"/api/admin/products/{prod_b_id}", headers=volt_headers).status_code == 404
        )
        assert client.get(f"/api/admin/products/{prod_b_id}", headers=bm_headers).status_code == 403

        # 5. GET /api/admin/orders/{order_id}
        g_ord = client.get(f"/api/admin/orders/{order_b_id}", headers=kuro_headers)
        assert g_ord.status_code == 200, g_ord.text
        ord_body = g_ord.json()
        assert ord_body["id"] == order_b_id
        assert ord_body["version_lock"] >= 1
        assert len(ord_body["items"]) == 1
        assert ord_body["items"][0]["quantity"] == 2
        assert isinstance(ord_body["refunds"], list)
        assert (
            client.get(f"/api/admin/orders/{missing_id}", headers=kuro_headers).status_code == 404
        )
        assert (
            client.get(f"/api/admin/orders/{order_b_id}", headers=volt_headers).status_code == 404
        )
        assert client.get(f"/api/admin/orders/{order_b_id}", headers=bm_headers).status_code == 403

        # 6. GET /api/admin/hrm/employees/{employee_id}
        g_emp = client.get(f"/api/admin/hrm/employees/{emp_b_id}", headers=kuro_headers)
        assert g_emp.status_code == 200, g_emp.text
        assert g_emp.json()["id"] == emp_b_id
        assert g_emp.json()["version_lock"] >= 1
        assert (
            client.get(f"/api/admin/hrm/employees/{missing_id}", headers=kuro_headers).status_code
            == 404
        )
        assert (
            client.get(f"/api/admin/hrm/employees/{emp_b_id}", headers=bm_headers).status_code
            == 403
        )

        # 7. GET /api/admin/blog/{post_id}
        g_bl = client.get(f"/api/admin/blog/{blog_id}", headers=kuro_headers)
        assert g_bl.status_code == 200, g_bl.text
        assert g_bl.json()["id"] == blog_id
        assert g_bl.json()["version_lock"] >= 1
        assert client.get(f"/api/admin/blog/{missing_id}", headers=kuro_headers).status_code == 404
        assert client.get(f"/api/admin/blog/{blog_id}", headers=volt_headers).status_code == 404

        # 8. GET /api/admin/lookup/records/{record_id} (and alias /api/admin/lookup/{record_id})
        g_lk = client.get(f"/api/admin/lookup/records/{lookup_id}", headers=kuro_headers)
        assert g_lk.status_code == 200, g_lk.text
        assert g_lk.json()["id"] == lookup_id
        assert g_lk.json()["version_lock"] >= 1
        g_lk_alias = client.get(f"/api/admin/lookup/{lookup_id}", headers=kuro_headers)
        assert g_lk_alias.status_code == 200, g_lk_alias.text
        assert g_lk_alias.json()["id"] == lookup_id
        assert (
            client.get(f"/api/admin/lookup/records/{missing_id}", headers=kuro_headers).status_code
            == 404
        )
        assert (
            client.get(f"/api/admin/lookup/records/{lookup_id}", headers=volt_headers).status_code
            == 404
        )
    finally:
        if bm_user_id:
            client.delete(f"/api/admin/team/{bm_user_id}", headers=kuro_headers)
        _cleanup_user(bm_email)
        with company_session(_kuro_ctx()) as conn:
            if order_b_id:
                conn.execute(text("DELETE FROM orders WHERE id = :id"), {"id": UUID(order_b_id)})
            if prod_b_id:
                conn.execute(text("DELETE FROM products WHERE id = :id"), {"id": UUID(prod_b_id)})
            if cat_id:
                conn.execute(text("DELETE FROM categories WHERE id = :id"), {"id": UUID(cat_id)})
            if emp_b_id:
                conn.execute(text("DELETE FROM employees WHERE id = :id"), {"id": UUID(emp_b_id)})
            if blog_id:
                conn.execute(text("DELETE FROM blog_posts WHERE id = :id"), {"id": UUID(blog_id)})
            if lookup_id:
                conn.execute(
                    text("DELETE FROM lookup_records WHERE id = :id"), {"id": UUID(lookup_id)}
                )
            conn.execute(text("DELETE FROM branches WHERE id = :id"), {"id": UUID(branch_b_id)})


def test_cross_branch_idempotency_scoping_prevents_response_leak(client: TestClient) -> None:
    owner_token = login_as(client, "owner@kuro.dev")
    owner_headers = {"Authorization": f"Bearer {owner_token}", "X-Company-Slug": "kuro-group"}

    branches = [
        b
        for b in client.get("/api/admin/branches", headers=owner_headers).json()
        if b.get("is_active", True)
    ]
    branch_a_id = branches[0]["id"]

    br_b = client.post(
        "/api/admin/branches",
        headers=owner_headers,
        json={"code": f"CBI-{uuid4().hex[:4].upper()}", "name": "Cross Branch Idem B"},
    )
    assert br_b.status_code == 201, br_b.text
    branch_b_id = br_b.json()["id"]

    pw = "TempPassword123!"
    bm_a_email = f"cbi-bma-{uuid4().hex[:8]}@kuro.dev"
    bm_b_email = f"cbi-bmb-{uuid4().hex[:8]}@kuro.dev"
    acc_a_email = f"cbi-acca-{uuid4().hex[:8]}@kuro.dev"
    acc_b_email = f"cbi-accb-{uuid4().hex[:8]}@kuro.dev"
    created_user_ids: list[str] = []
    created_emp_ids: list[str] = []
    created_payroll_ids: list[str] = []
    created_journal_ids: list[str] = []
    idem_keys: list[str] = []
    pay_month = "2023-05"

    try:
        for email, role, bid in (
            (bm_a_email, "branch_manager", branch_a_id),
            (bm_b_email, "branch_manager", branch_b_id),
            (acc_a_email, "accountant", branch_a_id),
            (acc_b_email, "accountant", branch_b_id),
        ):
            inv = client.post(
                "/api/admin/team",
                headers=owner_headers,
                json={
                    "email": email,
                    "full_name": f"Scoped {role}",
                    "password": pw,
                    "role": role,
                    "branch_id": bid,
                },
            )
            assert inv.status_code == 201, inv.text
            created_user_ids.append(inv.json()["user_id"])

        for bid in (branch_a_id, branch_b_id):
            emp = client.post(
                "/api/admin/hrm/employees",
                headers=owner_headers,
                json={
                    "branch_id": bid,
                    "employee_code": f"CB-{uuid4().hex[:6].upper()}",
                    "full_name": "Scoped Payroll Staff",
                    "email": f"cbi-emp-{uuid4().hex[:6]}@kuro.dev",
                    "department": "Ops",
                    "job_title": "Staff",
                    "monthly_salary_cents": 120000,
                },
            )
            assert emp.status_code == 201, emp.text
            created_emp_ids.append(emp.json()["id"])

        bm_a_headers = {
            "Authorization": f"Bearer {login_as(client, bm_a_email, pw)}",
            "X-Company-Slug": "kuro-group",
        }
        bm_b_headers = {
            "Authorization": f"Bearer {login_as(client, bm_b_email, pw)}",
            "X-Company-Slug": "kuro-group",
        }
        acc_a_headers = {
            "Authorization": f"Bearer {login_as(client, acc_a_email, pw)}",
            "X-Company-Slug": "kuro-group",
        }
        acc_b_headers = {
            "Authorization": f"Bearer {login_as(client, acc_b_email, pw)}",
            "X-Company-Slug": "kuro-group",
        }

        # 1. HRM Payroll: Branch A & Branch B managers omit branch_id with same Idempotency-Key
        #    Branch B manager MUST receive 409 Conflict (never Branch A's cached payroll run!)
        payroll_key = f"idem-cbi-pay-{uuid4().hex[:10]}"
        idem_keys.append(payroll_key)
        p_a = client.post(
            "/api/admin/hrm/payroll/run",
            headers={**bm_a_headers, "Idempotency-Key": payroll_key},
            json={"pay_month": pay_month},
        )
        assert p_a.status_code == 201, p_a.text
        created_payroll_ids.append(p_a.json()["id"])
        created_journal_ids.append(p_a.json()["journal_entry_id"])
        assert p_a.json()["branch_id"] == branch_a_id

        p_b = client.post(
            "/api/admin/hrm/payroll/run",
            headers={**bm_b_headers, "Idempotency-Key": payroll_key},
            json={"pay_month": pay_month},
        )
        assert p_b.status_code == 409, p_b.text
        assert p_b.headers.get("Idempotency-Replayed") is None

        # 2. Accounting Journals: Branch A & Branch B accountants omit branch_id with same key
        #    Branch B accountant MUST receive 409 Conflict (never Branch A's cached journal!)
        journal_key = f"idem-cbi-jrn-{uuid4().hex[:10]}"
        idem_keys.append(journal_key)
        journal_body = {
            "description": "Cross-branch idempotency test journal",
            "lines": [
                {"account_code": "1120", "debit_cents": 2500, "credit_cents": 0},
                {"account_code": "4100", "debit_cents": 0, "credit_cents": 2500},
            ],
        }
        j_a = client.post(
            "/api/admin/accounting/journals",
            headers={**acc_a_headers, "Idempotency-Key": journal_key},
            json=journal_body,
        )
        assert j_a.status_code == 201, j_a.text
        created_journal_ids.append(j_a.json()["id"])

        j_b = client.post(
            "/api/admin/accounting/journals",
            headers={**acc_b_headers, "Idempotency-Key": journal_key},
            json=journal_body,
        )
        assert j_b.status_code == 409, j_b.text
        assert j_b.headers.get("Idempotency-Replayed") is None
    finally:
        for uid in created_user_ids:
            client.delete(f"/api/admin/team/{uid}", headers=owner_headers)
        for email in (bm_a_email, bm_b_email, acc_a_email, acc_b_email):
            _cleanup_user(email)
        with company_session(_kuro_ctx()) as conn:
            for pid in created_payroll_ids:
                conn.execute(text("DELETE FROM payroll_runs WHERE id = :id"), {"id": UUID(pid)})
            for jid in created_journal_ids:
                conn.execute(text("DELETE FROM journal_entries WHERE id = :id"), {"id": UUID(jid)})
            for eid in created_emp_ids:
                conn.execute(text("DELETE FROM employees WHERE id = :id"), {"id": UUID(eid)})
            for key in idem_keys:
                conn.execute(
                    text("DELETE FROM idempotency_keys WHERE idempotency_key = :k"),
                    {"k": key},
                )
            conn.execute(text("DELETE FROM branches WHERE id = :id"), {"id": UUID(branch_b_id)})
