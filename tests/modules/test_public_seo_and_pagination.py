from __future__ import annotations

from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from sqlalchemy import text

from app.platform.companies.infrastructure.repository import SqlAlchemyCompanyRepository
from app.shared_kernel.infrastructure.db.session import company_session
from tests.conftest import login_as


def test_public_product_detail_and_inactive_exclusion(client: TestClient) -> None:
    owner_token = login_as(client, "owner@kuro.dev")
    owner_headers = {"Authorization": f"Bearer {owner_token}", "X-Company-Slug": "kuro-group"}
    pub_headers = {"X-Company-Slug": "kuro-group"}

    # 1. Seeded active SKU works (case-insensitive) with company, ui_config, product & branch_stock
    resp = client.get("/api/public/products/kuro-shl-01", headers=pub_headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["company"]["slug"] == "kuro-group"
    assert set(body["company"].keys()) >= {
        "id",
        "slug",
        "name",
        "industry",
        "schema_name",
        "plan_code",
        "enabled_modules",
    }
    assert body["ui_config"]["brand_name"]
    assert body["product"]["sku"] == "KURO-SHL-01"
    assert body["product"]["is_active"] is True
    assert isinstance(body["branch_stock"], list)
    assert len(body["branch_stock"]) >= 1
    first_stock = body["branch_stock"][0]
    assert set(first_stock.keys()) == {"branch_id", "branch_name", "city", "stock_qty"}

    # 2. Unknown SKU returns 404, and cross-tenant SKU is isolated by schema + FORCE RLS
    missing = client.get("/api/public/products/UNKNOWN-SKU-999", headers=pub_headers)
    assert missing.status_code == 404, missing.text
    cross_tenant = client.get(
        "/api/public/products/KURO-SHL-01",
        headers={"X-Company-Slug": "volt-labs"},
    )
    assert cross_tenant.status_code == 404, cross_tenant.text
    volt_own = client.get(
        "/api/public/products/VOLT-KB-75",
        headers={"X-Company-Slug": "volt-labs"},
    )
    assert volt_own.status_code == 200, volt_own.text
    assert volt_own.json()["company"]["slug"] == "volt-labs"

    # 3. Inactive product MUST NOT leak via public detail or sitemap-data
    temp_sku = f"SEO-INACT-{uuid4().hex[:6].upper()}"
    product_id: str | None = None
    try:
        created = client.post(
            "/api/admin/products",
            headers=owner_headers,
            json={
                "sku": temp_sku,
                "name": "Temporary Inactive SEO Item",
                "description": "Should hide when inactive",
                "price_cents": 5000,
                "stock_qty": 3,
            },
        )
        assert created.status_code == 201, created.text
        product_id = created.json()["id"]

        # Deactivate product
        deact = client.patch(
            f"/api/admin/products/{product_id}",
            headers=owner_headers,
            json={"is_active": False},
        )
        assert deact.status_code == 200, deact.text
        assert deact.json()["is_active"] is False

        # Public detail must return 404
        hidden_detail = client.get(f"/api/public/products/{temp_sku}", headers=pub_headers)
        assert hidden_detail.status_code == 404, hidden_detail.text

        # Sitemap data must exclude inactive product
        sitemap_hidden = client.get("/api/public/sitemap-data", headers=pub_headers)
        assert sitemap_hidden.status_code == 200, sitemap_hidden.text
        hidden_skus = {p["sku"] for p in sitemap_hidden.json()["product_skus"]}
        assert temp_sku not in hidden_skus

        # Reactivate -> visible in both detail and sitemap
        react = client.patch(
            f"/api/admin/products/{product_id}",
            headers=owner_headers,
            json={"is_active": True},
        )
        assert react.status_code == 200, react.text

        visible_detail = client.get(f"/api/public/products/{temp_sku}", headers=pub_headers)
        assert visible_detail.status_code == 200, visible_detail.text
        assert visible_detail.json()["product"]["sku"] == temp_sku

        sitemap_visible = client.get("/api/public/sitemap-data", headers=pub_headers)
        assert sitemap_visible.status_code == 200, sitemap_visible.text
        visible_products = sitemap_visible.json()["product_skus"]
        visible_skus = {p["sku"] for p in visible_products}
        assert temp_sku in visible_skus
        matched_item = next(p for p in visible_products if p["sku"] == temp_sku)
        assert "updated_at" in matched_item
        assert "created_at" not in matched_item
        assert all("updated_at" in p for p in visible_products)
    finally:
        if product_id:
            client.delete(f"/api/admin/products/{product_id}", headers=owner_headers)


def test_public_blog_detail_draft_exclusion_and_sitemap(client: TestClient) -> None:
    owner_token = login_as(client, "owner@kuro.dev")
    owner_headers = {"Authorization": f"Bearer {owner_token}", "X-Company-Slug": "kuro-group"}
    pub_headers = {"X-Company-Slug": "kuro-group"}

    # Missing slug -> 404
    missing = client.get("/api/public/blog/non-existent-slug-xyz", headers=pub_headers)
    assert missing.status_code == 404, missing.text

    draft_slug = f"seo-draft-{uuid4().hex[:8]}"
    post_id: str | None = None
    try:
        created = client.post(
            "/api/admin/blog",
            headers=owner_headers,
            json={
                "slug": draft_slug,
                "title": "Upcoming Draft Announcement",
                "excerpt": "Private draft excerpt",
                "content_md": "# Confidential Draft",
                "seo_title": "Draft SEO Title",
                "seo_description": "Draft SEO Description",
                "author_name": "Editorial QA",
                "is_published": False,
            },
        )
        assert created.status_code == 201, created.text
        post_id = created.json()["id"]

        # Draft post MUST return 404 on public detail endpoint
        draft_detail = client.get(f"/api/public/blog/{draft_slug}", headers=pub_headers)
        assert draft_detail.status_code == 404, draft_detail.text

        # Draft post MUST be absent from sitemap-data
        sitemap_before = client.get("/api/public/sitemap-data", headers=pub_headers)
        assert sitemap_before.status_code == 200, sitemap_before.text
        sm_before = sitemap_before.json()
        assert sm_before["company_slug"] == "kuro-group"
        assert sm_before["brand_name"]
        assert sm_before["updated_at"]
        slugs_before = {b["slug"] for b in sm_before["blog_slugs"]}
        assert draft_slug not in slugs_before

        # Publish the post
        published = client.patch(
            f"/api/admin/blog/{post_id}",
            headers=owner_headers,
            json={"is_published": True},
        )
        assert published.status_code == 200, published.text
        assert published.json()["is_published"] is True

        # Now public detail returns 200 (case-insensitive)
        pub_detail = client.get(f"/api/public/blog/{draft_slug.upper()}", headers=pub_headers)
        assert pub_detail.status_code == 200, pub_detail.text
        detail_body = pub_detail.json()
        assert detail_body["company"]["slug"] == "kuro-group"
        assert detail_body["ui_config"]["brand_name"]
        assert detail_body["post"]["slug"] == draft_slug
        assert detail_body["post"]["is_published"] is True

        # And sitemap-data now includes the published post
        sitemap_after = client.get("/api/public/sitemap-data", headers=pub_headers)
        assert sitemap_after.status_code == 200, sitemap_after.text
        slugs_after = {b["slug"] for b in sitemap_after.json()["blog_slugs"]}
        assert draft_slug in slugs_after
    finally:
        if post_id:
            client.delete(f"/api/admin/blog/{post_id}", headers=owner_headers)


def test_admin_search_filter_and_pagination_headers(client: TestClient) -> None:
    owner_token = login_as(client, "owner@kuro.dev")
    owner_headers = {"Authorization": f"Bearer {owner_token}", "X-Company-Slug": "kuro-group"}

    # 1. Products pagination & search
    prod_page = client.get(
        "/api/admin/products?q=KURO-SHL-01&page=1&page_size=1",
        headers=owner_headers,
    )
    assert prod_page.status_code == 200, prod_page.text
    assert "X-Total-Count" in prod_page.headers
    assert int(prod_page.headers["X-Total-Count"]) >= 1
    prod_items = prod_page.json()
    assert len(prod_items) == 1
    assert prod_items[0]["sku"] == "KURO-SHL-01"

    prod_all_page1 = client.get(
        "/api/admin/products?page=1&page_size=1",
        headers=owner_headers,
    )
    assert prod_all_page1.status_code == 200, prod_all_page1.text
    assert int(prod_all_page1.headers["X-Total-Count"]) >= 2
    assert len(prod_all_page1.json()) == 1

    prod_all_page2 = client.get(
        "/api/admin/products?page=2&page_size=1",
        headers=owner_headers,
    )
    assert prod_all_page2.status_code == 200, prod_all_page2.text
    assert prod_all_page2.headers["X-Total-Count"] == prod_all_page1.headers["X-Total-Count"]
    assert len(prod_all_page2.json()) == 1
    assert prod_all_page2.json()[0]["id"] != prod_all_page1.json()[0]["id"]

    # 2. Orders search, status filter & pagination (create 1 temporary order so test is repeatable)
    temp_sku = f"ORD-PG-{uuid4().hex[:6].upper()}"
    product_id: str | None = None
    order_id: str | None = None
    try:
        prod_resp = client.post(
            "/api/admin/products",
            headers=owner_headers,
            json={
                "sku": temp_sku,
                "name": "Pagination Order Item",
                "price_cents": 4500,
                "stock_qty": 5,
            },
        )
        assert prod_resp.status_code == 201, prod_resp.text
        product_id = prod_resp.json()["id"]

        unique_buyer = f"PageBuyer-{uuid4().hex[:6]}"
        order_resp = client.post(
            "/api/storefront/orders",
            headers={"X-Company-Slug": "kuro-group"},
            json={
                "customer_name": unique_buyer,
                "customer_email": f"{unique_buyer.lower()}@example.com",
                "items": [{"product_id": product_id, "quantity": 1}],
            },
        )
        assert order_resp.status_code == 201, order_resp.text
        order_data = order_resp.json()
        order_id = order_data["order_id"]

        orders_page = client.get(
            "/api/admin/orders?page=1&page_size=1",
            headers=owner_headers,
        )
        assert orders_page.status_code == 200, orders_page.text
        assert "X-Total-Count" in orders_page.headers
        assert int(orders_page.headers["X-Total-Count"]) >= 1
        assert len(orders_page.json()) == 1

        orders_filtered = client.get(
            f"/api/admin/orders?q={unique_buyer}&status=pending_payment&page=1&page_size=1",
            headers=owner_headers,
        )
        assert orders_filtered.status_code == 200, orders_filtered.text
        assert int(orders_filtered.headers["X-Total-Count"]) == 1
        filtered_rows = orders_filtered.json()
        assert len(filtered_rows) == 1
        assert filtered_rows[0]["id"] == order_id

        orders_wrong_status = client.get(
            f"/api/admin/orders?q={unique_buyer}&status=fulfilled&page=1&page_size=1",
            headers=owner_headers,
        )
        assert orders_wrong_status.status_code == 200, orders_wrong_status.text
        assert int(orders_wrong_status.headers["X-Total-Count"]) == 0
        assert orders_wrong_status.json() == []
    finally:
        if order_id:
            ctx = SqlAlchemyCompanyRepository().get_active_company_by_slug("kuro-group")
            with company_session(ctx) as conn:
                conn.execute(text("DELETE FROM orders WHERE id = :oid"), {"oid": UUID(order_id)})
        if product_id:
            client.delete(f"/api/admin/products/{product_id}", headers=owner_headers)

    # 3. HRM employees search & pagination
    emp_page = client.get(
        "/api/admin/hrm/employees?page=1&page_size=1",
        headers=owner_headers,
    )
    assert emp_page.status_code == 200, emp_page.text
    assert "X-Total-Count" in emp_page.headers
    assert int(emp_page.headers["X-Total-Count"]) >= 2
    assert len(emp_page.json()) == 1

    emp_search = client.get(
        "/api/admin/hrm/employees?q=Finance&page=1&page_size=10",
        headers=owner_headers,
    )
    assert emp_search.status_code == 200, emp_search.text
    assert int(emp_search.headers["X-Total-Count"]) >= 1
    assert all(
        "finance" in (e["department"] + e["full_name"] + e["email"] + e["employee_code"]).lower()
        for e in emp_search.json()
    )


def test_suspended_company_sitemap_returns_404(client: TestClient) -> None:
    repo = SqlAlchemyCompanyRepository()
    volt = repo.get_active_company_by_slug("volt-labs")
    platform_token = login_as(client, "platform@nexus.dev")
    platform_headers = {"Authorization": f"Bearer {platform_token}"}

    try:
        suspend_resp = client.patch(
            f"/api/platform/companies/{volt.company_id}/status",
            headers=platform_headers,
            json={"status": "suspended"},
        )
        assert suspend_resp.status_code == 200, suspend_resp.text

        sitemap_resp = client.get(
            "/api/public/sitemap-data",
            headers={"X-Company-Slug": "volt-labs"},
        )
        assert sitemap_resp.status_code == 404, sitemap_resp.text
    finally:
        client.patch(
            f"/api/platform/companies/{volt.company_id}/status",
            headers=platform_headers,
            json={"status": "active"},
        )
