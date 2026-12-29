from __future__ import annotations

from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from sqlalchemy import text

from app.platform.companies.infrastructure.repository import SqlAlchemyCompanyRepository
from app.shared_kernel.infrastructure.db.session import company_session, control_session
from tests.conftest import login_as


def _cleanup_user_by_email(email: str) -> None:
    with control_session() as conn:
        conn.execute(
            text("DELETE FROM public.users WHERE lower(email) = lower(:email)"),
            {"email": email},
        )


def _ensure_two_active_branches(
    client: TestClient, owner_headers: dict[str, str]
) -> tuple[dict[str, str], dict[str, str], str | None]:
    branches = [
        b
        for b in client.get("/api/admin/branches", headers=owner_headers).json()
        if b.get("is_active", True)
    ]
    created_branch_id: str | None = None
    if len(branches) < 2:
        resp = client.post(
            "/api/admin/branches",
            headers=owner_headers,
            json={
                "code": f"TB-{str(uuid4())[:4].upper()}",
                "name": "Temp Branch B",
                "city": "Da Nang",
            },
        )
        assert resp.status_code == 201, resp.text
        created_branch_id = resp.json()["id"]
        branches = [
            b
            for b in client.get("/api/admin/branches", headers=owner_headers).json()
            if b.get("is_active", True)
        ]
    assert len(branches) >= 2
    return branches[0], branches[1], created_branch_id


def test_commerce_crud_and_branch_scope_enforcement(client: TestClient) -> None:
    owner_token = login_as(client, "owner@kuro.dev")
    owner_headers = {"Authorization": f"Bearer {owner_token}", "X-Company-Slug": "kuro-group"}

    branch_a, branch_b, temp_branch_id = _ensure_two_active_branches(client, owner_headers)
    branch_a_id = branch_a["id"]
    branch_b_id = branch_b["id"]

    seller_email = f"scoped-seller-{uuid4().hex[:8]}@kuro.dev"
    seller_password = "TempSeller123!"
    seller_user_id: str | None = None

    cat_id: str | None = None
    other_cat_id: str | None = None
    created_product_ids: list[str] = []
    created_order_ids: list[str] = []

    try:
        # Invite temporary seller strictly scoped to Branch A
        invited = client.post(
            "/api/admin/team",
            headers=owner_headers,
            json={
                "email": seller_email,
                "full_name": "Branch A Seller",
                "password": seller_password,
                "role": "seller",
                "branch_id": branch_a_id,
            },
        )
        assert invited.status_code == 201, invited.text
        seller_user_id = invited.json()["user_id"]

        seller_token = login_as(client, seller_email, seller_password)
        seller_headers = {"Authorization": f"Bearer {seller_token}", "X-Company-Slug": "kuro-group"}

        # 1. Owner creates & edits a Category via PATCH /api/admin/categories/{id}
        cat_slug = f"cat-{uuid4().hex[:6]}"
        cat_resp = client.post(
            "/api/admin/categories",
            headers=owner_headers,
            json={
                "name": "Seasonal Gear",
                "slug": cat_slug,
                "description": "Initial description",
                "sort_order": 5,
                "is_visible": True,
            },
        )
        assert cat_resp.status_code == 201, cat_resp.text
        cat_id = cat_resp.json()["id"]

        other_cat_slug = f"cat-other-{uuid4().hex[:6]}"
        other_cat_resp = client.post(
            "/api/admin/categories",
            headers=owner_headers,
            json={"name": "Other Cat", "slug": other_cat_slug},
        )
        assert other_cat_resp.status_code == 201, other_cat_resp.text
        other_cat_id = other_cat_resp.json()["id"]

        updated_slug = f"cat-upd-{uuid4().hex[:6]}"
        cat_patch = client.patch(
            f"/api/admin/categories/{cat_id}",
            headers=owner_headers,
            json={
                "name": "Updated Seasonal Gear",
                "slug": updated_slug,
                "description": "Refined description",
                "sort_order": 9,
                "is_visible": False,
            },
        )
        assert cat_patch.status_code == 200, cat_patch.text
        patched_cat = cat_patch.json()
        assert patched_cat["id"] == cat_id
        assert patched_cat["name"] == "Updated Seasonal Gear"
        assert patched_cat["slug"] == updated_slug
        assert patched_cat["description"] == "Refined description"
        assert patched_cat["sort_order"] == 9
        assert patched_cat["is_visible"] is False

        # Duplicate slug conflict -> 409, missing category -> 404
        assert (
            client.patch(
                f"/api/admin/categories/{cat_id}",
                headers=owner_headers,
                json={"slug": other_cat_slug},
            ).status_code
            == 409
        )
        assert (
            client.patch(
                f"/api/admin/categories/{uuid4()}",
                headers=owner_headers,
                json={"name": "Ghost Category"},
            ).status_code
            == 404
        )

        # 2. Owner creates & edits a Product in Branch B, plus a company-wide product
        prod_b_resp = client.post(
            "/api/admin/products",
            headers=owner_headers,
            json={
                "sku": f"BRB-{uuid4().hex[:6].upper()}",
                "name": "Branch B Jacket",
                "description": "Branch B exclusive",
                "branch_id": branch_b_id,
                "category_id": cat_id,
                "price_cents": 15000,
                "stock_qty": 20,
            },
        )
        assert prod_b_resp.status_code == 201, prod_b_resp.text
        prod_b_id = prod_b_resp.json()["id"]
        created_product_ids.append(prod_b_id)

        prod_b_patch = client.patch(
            f"/api/admin/products/{prod_b_id}",
            headers=owner_headers,
            json={
                "name": "Branch B Jacket Pro",
                "description": "Updated Branch B exclusive",
                "price_cents": 17500,
                "stock_qty": 15,
                "is_active": True,
            },
        )
        assert prod_b_patch.status_code == 200, prod_b_patch.text
        patched_prod_b = prod_b_patch.json()
        assert patched_prod_b["id"] == prod_b_id
        assert patched_prod_b["name"] == "Branch B Jacket Pro"
        assert patched_prod_b["description"] == "Updated Branch B exclusive"
        assert patched_prod_b["price_cents"] == 17500
        assert patched_prod_b["stock_qty"] == 15
        assert patched_prod_b["branch_id"] == branch_b_id
        assert patched_prod_b["is_active"] is True

        prod_global_resp = client.post(
            "/api/admin/products",
            headers=owner_headers,
            json={
                "sku": f"GLB-{uuid4().hex[:6].upper()}",
                "name": "Company-Wide Tote",
                "branch_id": None,
                "price_cents": 4500,
                "stock_qty": 30,
            },
        )
        assert prod_global_resp.status_code == 201, prod_global_resp.text
        prod_global_id = prod_global_resp.json()["id"]
        created_product_ids.append(prod_global_id)

        # 3. Place Storefront Orders in Branch B and Branch A
        order_b_resp = client.post(
            "/api/storefront/orders",
            headers={"X-Company-Slug": "kuro-group"},
            json={
                "branch_id": branch_b_id,
                "customer_name": "Branch B Buyer",
                "customer_email": "buyer-b@example.com",
                "items": [{"product_id": prod_b_id, "quantity": 1}],
            },
        )
        assert order_b_resp.status_code == 201, order_b_resp.text
        order_b_id = order_b_resp.json()["order_id"]
        created_order_ids.append(order_b_id)

        order_a_resp = client.post(
            "/api/storefront/orders",
            headers={"X-Company-Slug": "kuro-group"},
            json={
                "branch_id": branch_a_id,
                "customer_name": "Branch A Buyer",
                "customer_email": "buyer-a@example.com",
                "items": [{"product_id": prod_global_id, "quantity": 1}],
            },
        )
        assert order_a_resp.status_code == 201, order_a_resp.text
        order_a_id = order_a_resp.json()["order_id"]
        created_order_ids.append(order_a_id)

        # 4. Branch-A-scoped Seller: Orders isolation & status update guards
        seller_orders_resp = client.get("/api/admin/orders", headers=seller_headers)
        assert seller_orders_resp.status_code == 200, seller_orders_resp.text
        seller_order_ids = {o["id"] for o in seller_orders_resp.json()}
        assert order_b_id not in seller_order_ids
        assert order_a_id in seller_order_ids

        # Spoofing branch_id query param to Branch B -> 403
        assert (
            client.get(
                f"/api/admin/orders?branch_id={branch_b_id}",
                headers=seller_headers,
            ).status_code
            == 403
        )

        # Updating Branch B order status -> 403
        assert (
            client.patch(
                f"/api/admin/orders/{order_b_id}/status",
                headers=seller_headers,
                json={"status": "processing"},
            ).status_code
            == 403
        )

        # Updating own Branch A order status -> 200
        ok_order_patch = client.patch(
            f"/api/admin/orders/{order_a_id}/status",
            headers=seller_headers,
            json={"status": "processing", "notes": "Packed at Branch A"},
        )
        assert ok_order_patch.status_code == 200, ok_order_patch.text
        assert ok_order_patch.json()["status"] == "processing"

        # 5. Branch-A-scoped Seller: Products isolation & mutation guards
        seller_prods_resp = client.get("/api/admin/products", headers=seller_headers)
        assert seller_prods_resp.status_code == 200, seller_prods_resp.text
        seller_prod_ids = {p["id"] for p in seller_prods_resp.json()}
        assert prod_b_id not in seller_prod_ids

        assert (
            client.get(
                f"/api/admin/products?branch_id={branch_b_id}",
                headers=seller_headers,
            ).status_code
            == 403
        )

        # Cannot edit or delete Branch B product -> 403
        assert (
            client.patch(
                f"/api/admin/products/{prod_b_id}",
                headers=seller_headers,
                json={"price_cents": 100},
            ).status_code
            == 403
        )
        assert (
            client.delete(
                f"/api/admin/products/{prod_b_id}",
                headers=seller_headers,
            ).status_code
            == 403
        )

        # Cannot edit or delete company-wide (branch_id=None) product -> 403
        assert (
            client.patch(
                f"/api/admin/products/{prod_global_id}",
                headers=seller_headers,
                json={"price_cents": 100},
            ).status_code
            == 403
        )
        assert (
            client.delete(
                f"/api/admin/products/{prod_global_id}",
                headers=seller_headers,
            ).status_code
            == 403
        )

        # POST /api/admin/products targeting Branch B -> 403
        assert (
            client.post(
                "/api/admin/products",
                headers=seller_headers,
                json={
                    "sku": f"FORB-{uuid4().hex[:6].upper()}",
                    "name": "Forbidden Branch B Item",
                    "branch_id": branch_b_id,
                    "price_cents": 5000,
                    "stock_qty": 5,
                },
            ).status_code
            == 403
        )

        # POST /api/admin/products targeting Branch A -> 201
        prod_a_resp = client.post(
            "/api/admin/products",
            headers=seller_headers,
            json={
                "sku": f"BRA-{uuid4().hex[:6].upper()}",
                "name": "Branch A Scarf",
                "branch_id": branch_a_id,
                "price_cents": 3500,
                "stock_qty": 12,
            },
        )
        assert prod_a_resp.status_code == 201, prod_a_resp.text
        prod_a_id = prod_a_resp.json()["id"]
        assert prod_a_resp.json()["branch_id"] == branch_a_id
        created_product_ids.append(prod_a_id)

        # POST /api/admin/products with branch_id=None auto-scopes to Branch A
        prod_a_auto = client.post(
            "/api/admin/products",
            headers=seller_headers,
            json={
                "sku": f"AUTO-{uuid4().hex[:6].upper()}",
                "name": "Auto-Scoped Branch A Cap",
                "price_cents": 2500,
                "stock_qty": 8,
            },
        )
        assert prod_a_auto.status_code == 201, prod_a_auto.text
        assert prod_a_auto.json()["branch_id"] == branch_a_id
        created_product_ids.append(prod_a_auto.json()["id"])

        # Cannot reassign own Branch A product to Branch B or company-wide (None) -> 403
        assert (
            client.patch(
                f"/api/admin/products/{prod_a_id}",
                headers=seller_headers,
                json={"branch_id": branch_b_id},
            ).status_code
            == 403
        )
        assert (
            client.patch(
                f"/api/admin/products/{prod_a_id}",
                headers=seller_headers,
                json={"branch_id": None},
            ).status_code
            == 403
        )

        # Can edit and delete own Branch A product -> 200 & 204
        ok_prod_patch = client.patch(
            f"/api/admin/products/{prod_a_id}",
            headers=seller_headers,
            json={"name": "Branch A Scarf Updated", "price_cents": 3900},
        )
        assert ok_prod_patch.status_code == 200, ok_prod_patch.text
        assert ok_prod_patch.json()["name"] == "Branch A Scarf Updated"
        assert ok_prod_patch.json()["price_cents"] == 3900

        del_own = client.delete(f"/api/admin/products/{prod_a_id}", headers=seller_headers)
        assert del_own.status_code == 204, del_own.text
        created_product_ids.remove(prod_a_id)

        # Missing product / order -> 404
        assert (
            client.patch(
                f"/api/admin/products/{uuid4()}",
                headers=owner_headers,
                json={"name": "Ghost"},
            ).status_code
            == 404
        )
        assert (
            client.delete(
                f"/api/admin/products/{uuid4()}",
                headers=owner_headers,
            ).status_code
            == 404
        )
        assert (
            client.patch(
                f"/api/admin/orders/{uuid4()}/status",
                headers=owner_headers,
                json={"status": "processing"},
            ).status_code
            == 404
        )
    finally:
        ctx = SqlAlchemyCompanyRepository().get_active_company_by_slug("kuro-group")
        if created_order_ids:
            with company_session(ctx) as conn:
                for oid in created_order_ids:
                    conn.execute(text("DELETE FROM orders WHERE id = :id"), {"id": UUID(oid)})
        for pid in created_product_ids:
            client.delete(f"/api/admin/products/{pid}", headers=owner_headers)
        if cat_id:
            client.delete(f"/api/admin/categories/{cat_id}", headers=owner_headers)
        if other_cat_id:
            client.delete(f"/api/admin/categories/{other_cat_id}", headers=owner_headers)
        if seller_user_id:
            client.delete(f"/api/admin/team/{seller_user_id}", headers=owner_headers)
        _cleanup_user_by_email(seller_email)
        if temp_branch_id:
            with company_session(ctx) as conn:
                conn.execute(
                    text("DELETE FROM branches WHERE id = :id"),
                    {"id": UUID(temp_branch_id)},
                )


def test_accounting_branch_scope_and_trial_balance_filtering(client: TestClient) -> None:
    owner_token = login_as(client, "owner@kuro.dev")
    owner_headers = {"Authorization": f"Bearer {owner_token}", "X-Company-Slug": "kuro-group"}

    branch_a, branch_b, temp_branch_id = _ensure_two_active_branches(client, owner_headers)
    branch_a_id = branch_a["id"]
    branch_b_id = branch_b["id"]

    acct_email = f"scoped-acct-{uuid4().hex[:8]}@kuro.dev"
    acct_password = "TempAcct123!"
    acct_user_id: str | None = None
    created_journal_ids: list[str] = []

    try:
        invited = client.post(
            "/api/admin/team",
            headers=owner_headers,
            json={
                "email": acct_email,
                "full_name": "Branch A Accountant",
                "password": acct_password,
                "role": "accountant",
                "branch_id": branch_a_id,
            },
        )
        assert invited.status_code == 201, invited.text
        acct_user_id = invited.json()["user_id"]

        acct_token = login_as(client, acct_email, acct_password)
        acct_headers = {"Authorization": f"Bearer {acct_token}", "X-Company-Slug": "kuro-group"}

        # Owner posts one balanced journal to Branch A and one to Branch B
        je_a_desc = f"Branch A Journal {uuid4().hex[:6]}"
        je_b_desc = f"Branch B Journal {uuid4().hex[:6]}"

        je_a = client.post(
            "/api/admin/accounting/journals",
            headers=owner_headers,
            json={
                "branch_id": branch_a_id,
                "description": je_a_desc,
                "lines": [
                    {"account_code": "1120", "debit_cents": 7700, "credit_cents": 0},
                    {"account_code": "4000", "debit_cents": 0, "credit_cents": 7700},
                ],
            },
        )
        assert je_a.status_code == 201, je_a.text
        je_a_id = je_a.json()["id"]
        created_journal_ids.append(je_a_id)

        je_b = client.post(
            "/api/admin/accounting/journals",
            headers=owner_headers,
            json={
                "branch_id": branch_b_id,
                "description": je_b_desc,
                "lines": [
                    {"account_code": "1120", "debit_cents": 9900, "credit_cents": 0},
                    {"account_code": "4000", "debit_cents": 0, "credit_cents": 9900},
                ],
            },
        )
        assert je_b.status_code == 201, je_b.text
        je_b_id = je_b.json()["id"]
        created_journal_ids.append(je_b_id)

        # Owner filtering trial-balance by Branch A vs Branch B
        tb_a_owner = client.get(
            f"/api/admin/accounting/trial-balance?branch_id={branch_a_id}",
            headers=owner_headers,
        )
        assert tb_a_owner.status_code == 200, tb_a_owner.text
        tb_a_data = tb_a_owner.json()
        assert tb_a_data["balanced"] is True
        assert any(e["id"] == je_a_id for e in tb_a_data["recent_entries"])
        assert all(e["id"] != je_b_id for e in tb_a_data["recent_entries"])

        tb_b_owner = client.get(
            f"/api/admin/accounting/trial-balance?branch_id={branch_b_id}",
            headers=owner_headers,
        )
        assert tb_b_owner.status_code == 200, tb_b_owner.text
        tb_b_data = tb_b_owner.json()
        assert tb_b_data["balanced"] is True
        assert any(e["id"] == je_b_id for e in tb_b_data["recent_entries"])
        assert all(e["id"] != je_a_id for e in tb_b_data["recent_entries"])
        assert tb_b_data["total_debit_cents"] >= 9900

        # Branch-A-scoped Accountant cannot post journal to Branch B -> 403
        forb_je = client.post(
            "/api/admin/accounting/journals",
            headers=acct_headers,
            json={
                "branch_id": branch_b_id,
                "description": "Unauthorized sibling branch journal",
                "lines": [
                    {"account_code": "1120", "debit_cents": 500, "credit_cents": 0},
                    {"account_code": "4000", "debit_cents": 0, "credit_cents": 500},
                ],
            },
        )
        assert forb_je.status_code == 403, forb_je.text

        # Branch-A-scoped Accountant cannot query Branch B trial balance -> 403
        assert (
            client.get(
                f"/api/admin/accounting/trial-balance?branch_id={branch_b_id}",
                headers=acct_headers,
            ).status_code
            == 403
        )

        # Branch-A-scoped Accountant posting without branch_id auto-scopes to Branch A -> 201
        je_auto = client.post(
            "/api/admin/accounting/journals",
            headers=acct_headers,
            json={
                "description": f"Scoped Auto Journal {uuid4().hex[:6]}",
                "lines": [
                    {"account_code": "1120", "debit_cents": 3300, "credit_cents": 0},
                    {"account_code": "4000", "debit_cents": 0, "credit_cents": 3300},
                ],
            },
        )
        assert je_auto.status_code == 201, je_auto.text
        je_auto_id = je_auto.json()["id"]
        created_journal_ids.append(je_auto_id)

        # Branch-A-scoped Accountant GET /trial-balance automatically scoped to Branch A
        tb_acct = client.get("/api/admin/accounting/trial-balance", headers=acct_headers)
        assert tb_acct.status_code == 200, tb_acct.text
        tb_acct_data = tb_acct.json()
        assert tb_acct_data["balanced"] is True
        assert any(e["id"] == je_a_id for e in tb_acct_data["recent_entries"])
        assert any(e["id"] == je_auto_id for e in tb_acct_data["recent_entries"])
        assert all(e["id"] != je_b_id for e in tb_acct_data["recent_entries"])
        # Total debit on Branch A increased by exactly 3300 after je_auto
        assert tb_acct_data["total_debit_cents"] == tb_a_data["total_debit_cents"] + 3300
    finally:
        ctx = SqlAlchemyCompanyRepository().get_active_company_by_slug("kuro-group")
        if created_journal_ids:
            with company_session(ctx) as conn:
                for jid in created_journal_ids:
                    conn.execute(
                        text("DELETE FROM journal_entries WHERE id = :id"),
                        {"id": UUID(jid)},
                    )
        if acct_user_id:
            client.delete(f"/api/admin/team/{acct_user_id}", headers=owner_headers)
        _cleanup_user_by_email(acct_email)
        if temp_branch_id:
            with company_session(ctx) as conn:
                conn.execute(
                    text("DELETE FROM branches WHERE id = :id"),
                    {"id": UUID(temp_branch_id)},
                )
