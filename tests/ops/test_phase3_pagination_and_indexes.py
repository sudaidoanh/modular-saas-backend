from __future__ import annotations

from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from sqlalchemy import text

from app.platform.companies.infrastructure.repository import SqlAlchemyCompanyRepository
from app.shared_kernel.infrastructure.db.session import admin_transaction, company_session
from tests.conftest import login_as

EXPECTED_PHASE3_INDEXES: tuple[str, ...] = (
    "idx_products_company_cat_active_created",
    "idx_products_company_branch_active_created",
    "idx_products_company_lower_sku",
    "idx_products_company_lower_name",
    "idx_categories_company_vis_sort",
    "idx_orders_company_branch_status_created",
    "idx_orders_company_status_created",
    "idx_orders_company_email_created",
    "idx_branch_inv_company_branch_prod",
    "idx_stock_transfers_company_created",
    "idx_stock_transfers_company_from_to",
    "idx_employees_company_branch_status",
    "idx_payroll_runs_company_branch_month",
    "idx_blog_posts_company_pub_created",
    "idx_lookup_records_company_cat_created",
    "idx_journal_entries_company_branch_date",
    "idx_audit_logs_company_branch_created",
    "idx_audit_logs_company_action_created",
    "idx_outbox_events_company_status_next",
    "idx_async_jobs_company_status_created",
)

EXPECTED_PHASE3_COLUMNS: tuple[tuple[str, str], ...] = (
    ("products", "translations_json"),
    ("categories", "translations_json"),
    ("blog_posts", "translations_json"),
    ("lookup_records", "description"),
    ("lookup_records", "translations_json"),
    ("branches", "description"),
    ("branches", "translations_json"),
    ("workspace_ui_configs", "logo_url"),
    ("workspace_ui_configs", "show_storefront_sidebar"),
    ("workspace_ui_configs", "storefront_sidebar_json"),
    ("workspace_ui_configs", "home_featured_limit"),
    ("workspace_ui_configs", "home_blog_limit"),
    ("workspace_ui_configs", "home_lookup_limit"),
    ("workspace_ui_configs", "translations_json"),
)


def _owner_headers(
    client: TestClient, email: str = "owner@kuro.dev", slug: str = "kuro-group"
) -> dict[str, str]:
    token = login_as(client, email)
    return {"Authorization": f"Bearer {token}", "X-Company-Slug": slug}


def test_migration_0006_columns_and_all_20_composite_indexes(client: TestClient) -> None:
    platform_token = login_as(client, "platform@nexus.dev")
    platform_headers = {"Authorization": f"Bearer {platform_token}"}

    status_resp = client.get("/api/platform/migrations/status", headers=platform_headers)
    assert status_resp.status_code == 200, status_resp.text
    body = status_resp.json()
    assert body["latest_company_version"] == "0007_phase4c_maintenance_access_requests"
    assert body["total_company_migrations"] == 7

    schemas_by_name = {s["target_schema"]: s for s in body["schemas"]}
    for schema_name in ("company_kuro_group", "company_volt_labs"):
        assert (
            schemas_by_name[schema_name]["latest_version"]
            == "0007_phase4c_maintenance_access_requests"
        )
        assert schemas_by_name[schema_name]["up_to_date"] is True

    with admin_transaction() as conn:
        idx_rows = (
            conn.execute(
                text("SELECT indexname FROM pg_indexes WHERE schemaname = 'company_kuro_group'")
            )
            .scalars()
            .all()
        )
        existing_indexes = {str(name) for name in idx_rows}

        col_rows = conn.execute(
            text(
                "SELECT table_name, column_name FROM information_schema.columns "
                "WHERE table_schema = 'company_kuro_group'"
            )
        ).all()
        existing_columns = {(str(r[0]), str(r[1])) for r in col_rows}

    missing_indexes = [idx for idx in EXPECTED_PHASE3_INDEXES if idx not in existing_indexes]
    assert not missing_indexes, f"Missing composite indexes: {missing_indexes}"

    missing_columns = [col for col in EXPECTED_PHASE3_COLUMNS if col not in existing_columns]
    assert not missing_columns, f"Missing Phase 3 columns: {missing_columns}"


def test_pagination_cap_422_across_admin_public_and_platform_endpoints(client: TestClient) -> None:
    owner_h = _owner_headers(client)
    pub_h = {"X-Company-Slug": "kuro-group"}
    platform_token = login_as(client, "platform@nexus.dev")
    platform_h = {"Authorization": f"Bearer {platform_token}"}

    endpoints: list[tuple[str, dict[str, str]]] = [
        ("/api/admin/products", owner_h),
        ("/api/admin/orders", owner_h),
        ("/api/admin/categories", owner_h),
        ("/api/admin/branches", owner_h),
        ("/api/admin/team", owner_h),
        ("/api/admin/inventory", owner_h),
        ("/api/admin/inventory/transfers", owner_h),
        ("/api/admin/blog", owner_h),
        ("/api/admin/lookup/records", owner_h),
        ("/api/admin/accounting/journals", owner_h),
        ("/api/admin/hrm/employees", owner_h),
        ("/api/admin/hrm/payroll", owner_h),
        ("/api/admin/jobs", owner_h),
        ("/api/admin/audit/logs", owner_h),
        ("/api/admin/audit/outbox", owner_h),
        ("/api/public/catalog", pub_h),
        ("/api/public/blog", pub_h),
        ("/api/public/lookup", pub_h),
        ("/api/platform/companies", platform_h),
    ]

    for path, headers in endpoints:
        r_page = client.get(f"{path}?page=201&page_size=10", headers=headers)
        assert r_page.status_code == 422, (
            f"{path} page=201 expected 422, got {r_page.status_code}: {r_page.text}"
        )

        r_size = client.get(f"{path}?page=1&page_size=201", headers=headers)
        assert r_size.status_code == 422, (
            f"{path} page_size=201 expected 422, got {r_size.status_code}: {r_size.text}"
        )

        r_ok = client.get(f"{path}?page=1&page_size=200", headers=headers)
        assert r_ok.status_code == 200, (
            f"{path} page_size=200 expected 200, got {r_ok.status_code}: {r_ok.text}"
        )
        assert "X-Total-Count" in r_ok.headers, f"{path} missing X-Total-Count header"


def test_categories_and_products_and_public_catalog_pagination_and_filters(
    client: TestClient,
) -> None:
    owner_h = _owner_headers(client)
    pub_h = {"X-Company-Slug": "kuro-group"}
    tag = uuid4().hex[:6]
    created_cat_ids: list[str] = []
    created_prod_ids: list[str] = []

    try:
        # Create 3 categories (2 visible, 1 hidden)
        for idx, is_vis in enumerate((True, True, False)):
            resp = client.post(
                "/api/admin/categories",
                headers=owner_h,
                json={
                    "name": f"Phase3Cat-{tag}-{idx}",
                    "slug": f"p3-cat-{tag}-{idx}",
                    "description": f"Cat {idx}",
                    "sort_order": 100 + idx,
                    "is_visible": is_vis,
                },
            )
            assert resp.status_code == 201, resp.text
            created_cat_ids.append(resp.json()["id"])

        # Paginate categories filtered by q
        c_p1 = client.get(
            f"/api/admin/categories?q=Phase3Cat-{tag}&page=1&page_size=2",
            headers=owner_h,
        )
        c_p2 = client.get(
            f"/api/admin/categories?q=Phase3Cat-{tag}&page=2&page_size=2",
            headers=owner_h,
        )
        assert c_p1.status_code == 200 and c_p2.status_code == 200
        assert int(c_p1.headers["X-Total-Count"]) == 3
        assert int(c_p2.headers["X-Total-Count"]) == 3
        assert len(c_p1.json()) == 2
        assert len(c_p2.json()) == 1
        assert {x["id"] for x in c_p1.json()}.isdisjoint({x["id"] for x in c_p2.json()})

        c_hidden = client.get(
            f"/api/admin/categories?q=Phase3Cat-{tag}&is_visible=false",
            headers=owner_h,
        )
        assert c_hidden.status_code == 200
        assert int(c_hidden.headers["X-Total-Count"]) == 1
        assert c_hidden.json()[0]["is_visible"] is False

        # Create 3 products in created_cat_ids[0]
        target_cat_id = created_cat_ids[0]
        target_cat_slug = f"p3-cat-{tag}-0"
        for idx in range(3):
            pr = client.post(
                "/api/admin/products",
                headers=owner_h,
                json={
                    "category_id": target_cat_id,
                    "sku": f"P3-{tag.upper()}-{idx}",
                    "name": f"Phase3Prod-{tag}-{idx}",
                    "description": "Filterable product",
                    "price_cents": 1000 + idx * 100,
                    "stock_qty": 5,
                },
            )
            assert pr.status_code == 201, pr.text
            created_prod_ids.append(pr.json()["id"])

        # Admin products filter by category_id + pagination
        ap1 = client.get(
            f"/api/admin/products?category_id={target_cat_id}&page=1&page_size=2",
            headers=owner_h,
        )
        ap2 = client.get(
            f"/api/admin/products?category_id={target_cat_id}&page=2&page_size=2",
            headers=owner_h,
        )
        assert ap1.status_code == 200 and ap2.status_code == 200
        assert int(ap1.headers["X-Total-Count"]) == 3
        assert len(ap1.json()) == 2 and len(ap2.json()) == 1
        assert {x["id"] for x in ap1.json()}.isdisjoint({x["id"] for x in ap2.json()})

        # Public catalog filter by category slug & q + pagination (excludes inactive)
        deact = client.patch(
            f"/api/admin/products/{created_prod_ids[2]}",
            headers=owner_h,
            json={"is_active": False},
        )
        assert deact.status_code == 200, deact.text

        pub_active = client.get(
            f"/api/public/catalog?category={target_cat_slug}&q=Phase3Prod-{tag}&page=1&page_size=2",
            headers=pub_h,
        )
        assert pub_active.status_code == 200, pub_active.text
        assert int(pub_active.headers["X-Total-Count"]) == 2

        # Reactivate and verify 2-page non-overlapping pagination
        react = client.patch(
            f"/api/admin/products/{created_prod_ids[2]}",
            headers=owner_h,
            json={"is_active": True},
        )
        assert react.status_code == 200, react.text

        pub1 = client.get(
            f"/api/public/catalog?category={target_cat_slug}&q=Phase3Prod-{tag}&page=1&page_size=2",
            headers=pub_h,
        )
        pub2 = client.get(
            f"/api/public/catalog?category={target_cat_slug}&q=Phase3Prod-{tag}&page=2&page_size=2",
            headers=pub_h,
        )
        assert pub1.status_code == 200, pub1.text
        assert pub2.status_code == 200, pub2.text
        assert int(pub1.headers["X-Total-Count"]) == 3
        assert int(pub2.headers["X-Total-Count"]) == 3
        assert len(pub1.json()) == 2 and len(pub2.json()) == 1
        assert {x["id"] for x in pub1.json()}.isdisjoint({x["id"] for x in pub2.json()})
    finally:
        for pid in created_prod_ids:
            client.delete(f"/api/admin/products/{pid}", headers=owner_h)
        for cid in created_cat_ids:
            client.delete(f"/api/admin/categories/{cid}", headers=owner_h)


def test_branches_team_inventory_and_transfers_pagination(client: TestClient) -> None:
    owner_h = _owner_headers(client)
    tag = uuid4().hex[:6]

    # Branches pagination & status filter
    b_p1 = client.get("/api/admin/branches?page=1&page_size=1", headers=owner_h)
    b_p2 = client.get("/api/admin/branches?page=2&page_size=1", headers=owner_h)
    assert b_p1.status_code == 200 and b_p2.status_code == 200
    assert int(b_p1.headers["X-Total-Count"]) >= 2
    assert len(b_p1.json()) == 1 and len(b_p2.json()) == 1
    assert b_p1.json()[0]["id"] != b_p2.json()[0]["id"]

    b_active = client.get("/api/admin/branches?status=active", headers=owner_h)
    assert b_active.status_code == 200
    assert all(b["is_active"] is True for b in b_active.json())

    # Team pagination & role filter
    t_p1 = client.get("/api/admin/team?page=1&page_size=1", headers=owner_h)
    t_p2 = client.get("/api/admin/team?page=2&page_size=1", headers=owner_h)
    assert t_p1.status_code == 200 and t_p2.status_code == 200
    assert int(t_p1.headers["X-Total-Count"]) >= 2
    assert len(t_p1.json()) == 1 and len(t_p2.json()) == 1
    assert t_p1.json()[0]["user_id"] != t_p2.json()[0]["user_id"]

    t_role = client.get("/api/admin/team?role=company_owner", headers=owner_h)
    assert t_role.status_code == 200
    assert int(t_role.headers["X-Total-Count"]) >= 1
    assert all(m["role"] == "company_owner" for m in t_role.json())

    # Inventory pagination & search
    inv_p1 = client.get("/api/admin/inventory?page=1&page_size=2", headers=owner_h)
    inv_p2 = client.get("/api/admin/inventory?page=2&page_size=2", headers=owner_h)
    assert inv_p1.status_code == 200 and inv_p2.status_code == 200
    inv_total = int(inv_p1.headers["X-Total-Count"])
    assert inv_total >= 2
    if inv_total > 2:
        assert {x["id"] for x in inv_p1.json()}.isdisjoint({x["id"] for x in inv_p2.json()})

    # Transfers pagination (create 3 temporary transfers between two active branches)
    branches = [b for b in b_active.json() if b["is_active"]]
    assert len(branches) >= 2
    from_bid = branches[0]["id"]
    to_bid = branches[1]["id"]
    prod_id: str | None = None
    try:
        pr = client.post(
            "/api/admin/products",
            headers=owner_h,
            json={
                "branch_id": from_bid,
                "sku": f"TRF-{tag.upper()}",
                "name": f"TransferProd-{tag}",
                "price_cents": 2000,
                "stock_qty": 20,
            },
        )
        assert pr.status_code == 201, pr.text
        prod_id = pr.json()["id"]

        for i in range(3):
            tr = client.post(
                "/api/admin/inventory/transfers",
                headers=owner_h,
                json={
                    "product_id": prod_id,
                    "from_branch_id": from_bid,
                    "to_branch_id": to_bid,
                    "quantity": 1,
                    "notes": f"p3-trf-{tag}-{i}",
                },
            )
            assert tr.status_code == 201, tr.text

        tr_p1 = client.get(
            f"/api/admin/inventory/transfers?branch_id={from_bid}&page=1&page_size=2",
            headers=owner_h,
        )
        tr_p2 = client.get(
            f"/api/admin/inventory/transfers?branch_id={from_bid}&page=2&page_size=2",
            headers=owner_h,
        )
        assert tr_p1.status_code == 200 and tr_p2.status_code == 200
        assert int(tr_p1.headers["X-Total-Count"]) >= 3
        assert len(tr_p1.json()) == 2
        assert len(tr_p2.json()) >= 1
        assert {x["id"] for x in tr_p1.json()}.isdisjoint({x["id"] for x in tr_p2.json()})
    finally:
        if prod_id:
            client.delete(f"/api/admin/products/{prod_id}", headers=owner_h)


def test_blog_and_lookup_admin_and_public_pagination_and_filters(client: TestClient) -> None:
    owner_h = _owner_headers(client)
    pub_h = {"X-Company-Slug": "kuro-group"}
    tag = uuid4().hex[:6]
    post_ids: list[str] = []
    rec_ids: list[str] = []

    try:
        # 3 blog posts: 2 published, 1 draft
        for idx, pub in enumerate((True, True, False)):
            bp = client.post(
                "/api/admin/blog",
                headers=owner_h,
                json={
                    "slug": f"p3-blog-{tag}-{idx}",
                    "title": f"Phase3Blog-{tag}-{idx}",
                    "excerpt": f"Excerpt {tag}",
                    "content_md": f"Body {idx}",
                    "is_published": pub,
                },
            )
            assert bp.status_code == 201, bp.text
            post_ids.append(bp.json()["id"])

        ab1 = client.get(
            f"/api/admin/blog?q=Phase3Blog-{tag}&page=1&page_size=2",
            headers=owner_h,
        )
        ab2 = client.get(
            f"/api/admin/blog?q=Phase3Blog-{tag}&page=2&page_size=2",
            headers=owner_h,
        )
        assert ab1.status_code == 200 and ab2.status_code == 200
        assert int(ab1.headers["X-Total-Count"]) == 3
        assert len(ab1.json()) == 2 and len(ab2.json()) == 1
        assert {x["id"] for x in ab1.json()}.isdisjoint({x["id"] for x in ab2.json()})

        ab_draft = client.get(
            f"/api/admin/blog?q=Phase3Blog-{tag}&is_published=false",
            headers=owner_h,
        )
        assert ab_draft.status_code == 200
        assert int(ab_draft.headers["X-Total-Count"]) == 1
        assert ab_draft.json()[0]["is_published"] is False

        pb1 = client.get(
            f"/api/public/blog?q=Phase3Blog-{tag}&page=1&page_size=1",
            headers=pub_h,
        )
        pb2 = client.get(
            f"/api/public/blog?q=Phase3Blog-{tag}&page=2&page_size=1",
            headers=pub_h,
        )
        assert pb1.status_code == 200 and pb2.status_code == 200
        assert int(pb1.headers["X-Total-Count"]) == 2
        assert len(pb1.json()) == 1 and len(pb2.json()) == 1
        assert pb1.json()[0]["id"] != pb2.json()[0]["id"]

        # 3 lookup records in a unique category
        cat_name = f"P3Cert-{tag}"
        for idx in range(3):
            lr = client.post(
                "/api/admin/lookup/records",
                headers=owner_h,
                json={
                    "record_code": f"P3LK-{tag.upper()}-{idx}",
                    "category": cat_name,
                    "subject_name": f"Phase3Subject-{tag}-{idx}",
                    "summary": "Verified",
                    "query_fee_cents": 250,
                },
            )
            assert lr.status_code == 201, lr.text
            rec_ids.append(lr.json()["id"])

        al1 = client.get(
            f"/api/admin/lookup/records?category={cat_name}&page=1&page_size=2",
            headers=owner_h,
        )
        al2 = client.get(
            f"/api/admin/lookup/records?category={cat_name}&page=2&page_size=2",
            headers=owner_h,
        )
        assert al1.status_code == 200 and al2.status_code == 200
        assert int(al1.headers["X-Total-Count"]) == 3
        assert len(al1.json()) == 2 and len(al2.json()) == 1
        assert {x["id"] for x in al1.json()}.isdisjoint({x["id"] for x in al2.json()})

        pl1 = client.get(
            f"/api/public/lookup?category={cat_name}&q=Phase3Subject-{tag}&page=1&page_size=2",
            headers=pub_h,
        )
        pl2 = client.get(
            f"/api/public/lookup?category={cat_name}&q=Phase3Subject-{tag}&page=2&page_size=2",
            headers=pub_h,
        )
        assert pl1.status_code == 200 and pl2.status_code == 200
        assert int(pl1.headers["X-Total-Count"]) == 3
        assert len(pl1.json()) == 2 and len(pl2.json()) == 1
        assert {x["record_code"] for x in pl1.json()}.isdisjoint(
            {x["record_code"] for x in pl2.json()}
        )
    finally:
        for pid in post_ids:
            client.delete(f"/api/admin/blog/{pid}", headers=owner_h)
        for rid in rec_ids:
            client.delete(f"/api/admin/lookup/records/{rid}", headers=owner_h)


def test_journals_payroll_employees_status_jobs_and_platform_companies_pagination(
    client: TestClient,
) -> None:
    owner_h = _owner_headers(client)
    platform_token = login_as(client, "platform@nexus.dev")
    platform_h = {"Authorization": f"Bearer {platform_token}"}
    tag = uuid4().hex[:6]
    journal_ids: list[str] = []
    payroll_ids: list[str] = []
    job_ids: list[str] = []

    try:
        # 1. Accounting journals pagination + date_from/date_to filter
        for idx, day in enumerate((10, 11, 12)):
            j = client.post(
                "/api/admin/accounting/journals",
                headers=owner_h,
                json={
                    "description": f"Phase3Journal-{tag}-{idx}",
                    "entry_date": f"2024-03-{day:02d}",
                    "lines": [
                        {"account_code": "1120", "debit_cents": 1000, "credit_cents": 0},
                        {"account_code": "4000", "debit_cents": 0, "credit_cents": 1000},
                    ],
                },
            )
            assert j.status_code == 201, j.text
            journal_ids.append(j.json()["id"])

        jp1 = client.get(
            "/api/admin/accounting/journals?date_from=2024-03-10&date_to=2024-03-12&page=1&page_size=2",
            headers=owner_h,
        )
        jp2 = client.get(
            "/api/admin/accounting/journals?date_from=2024-03-10&date_to=2024-03-12&page=2&page_size=2",
            headers=owner_h,
        )
        assert jp1.status_code == 200, jp1.text
        assert jp2.status_code == 200, jp2.text
        assert int(jp1.headers["X-Total-Count"]) >= 3
        assert len(jp1.json()) == 2 and len(jp2.json()) >= 1
        assert {x["id"] for x in jp1.json()}.isdisjoint({x["id"] for x in jp2.json()})

        # 2. HRM employees status filter + payroll pagination & pay_month filter
        emp_active = client.get(
            "/api/admin/hrm/employees?status=active&page=1&page_size=10",
            headers=owner_h,
        )
        assert emp_active.status_code == 200
        assert int(emp_active.headers["X-Total-Count"]) >= 1
        assert all(e["status"] == "active" for e in emp_active.json())

        for pm in ("2098-01", "2098-02", "2098-03"):
            pr_run = client.post(
                "/api/admin/hrm/payroll/run",
                headers=owner_h,
                json={"pay_month": pm},
            )
            assert pr_run.status_code == 201, pr_run.text
            pr_body = pr_run.json()
            payroll_ids.append(pr_body["id"])
            journal_ids.append(pr_body["journal_entry_id"])

        pay_p1 = client.get("/api/admin/hrm/payroll?page=1&page_size=2", headers=owner_h)
        pay_p2 = client.get("/api/admin/hrm/payroll?page=2&page_size=2", headers=owner_h)
        assert pay_p1.status_code == 200 and pay_p2.status_code == 200
        assert int(pay_p1.headers["X-Total-Count"]) >= 3
        assert len(pay_p1.json()) == 2 and len(pay_p2.json()) >= 1
        assert {x["id"] for x in pay_p1.json()}.isdisjoint({x["id"] for x in pay_p2.json()})

        pay_month_f = client.get("/api/admin/hrm/payroll?pay_month=2098-02", headers=owner_h)
        assert pay_month_f.status_code == 200
        assert int(pay_month_f.headers["X-Total-Count"]) == 1
        assert pay_month_f.json()[0]["pay_month"] == "2098-02"

        # 3. Async jobs pagination + status/job_type filter (drain queue cleanly via process)
        for _ in range(3):
            exp = client.post("/api/admin/jobs/export-orders", headers=owner_h)
            assert exp.status_code == 202, exp.text
            job_ids.append(exp.json()["job_id"])

        proc = client.post("/api/admin/jobs/process", headers=owner_h)
        assert proc.status_code == 200, proc.text

        jobs_p1 = client.get(
            "/api/admin/jobs?status=completed&job_type=export_orders&page=1&page_size=2",
            headers=owner_h,
        )
        jobs_p2 = client.get(
            "/api/admin/jobs?status=completed&job_type=export_orders&page=2&page_size=2",
            headers=owner_h,
        )
        assert jobs_p1.status_code == 200, jobs_p1.text
        assert jobs_p2.status_code == 200, jobs_p2.text
        assert int(jobs_p1.headers["X-Total-Count"]) >= 3
        assert len(jobs_p1.json()["jobs"]) == 2
        assert len(jobs_p2.json()["jobs"]) >= 1
        assert {x["id"] for x in jobs_p1.json()["jobs"]}.isdisjoint(
            {x["id"] for x in jobs_p2.json()["jobs"]}
        )

        # 4. Platform companies pagination + filters
        pc1 = client.get("/api/platform/companies?page=1&page_size=1", headers=platform_h)
        pc2 = client.get("/api/platform/companies?page=2&page_size=1", headers=platform_h)
        assert pc1.status_code == 200, pc1.text
        assert pc2.status_code == 200, pc2.text
        assert int(pc1.headers["X-Total-Count"]) >= 2
        assert len(pc1.json()) == 1 and len(pc2.json()) == 1
        assert pc1.json()[0]["id"] != pc2.json()[0]["id"]

        pc_q = client.get("/api/platform/companies?q=kuro&status=active", headers=platform_h)
        assert pc_q.status_code == 200
        assert int(pc_q.headers["X-Total-Count"]) == 1
        assert pc_q.json()[0]["slug"] == "kuro-group"
    finally:
        ctx = SqlAlchemyCompanyRepository().get_active_company_by_slug("kuro-group")
        with company_session(ctx) as conn:
            for pid in payroll_ids:
                conn.execute(text("DELETE FROM payroll_runs WHERE id = :id"), {"id": UUID(pid)})
            for jid in journal_ids:
                conn.execute(text("DELETE FROM journal_entries WHERE id = :id"), {"id": UUID(jid)})
            for job_id in job_ids:
                conn.execute(text("DELETE FROM async_jobs WHERE id = :id"), {"id": UUID(job_id)})
