from __future__ import annotations

import json
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from sqlalchemy import text

from app.platform.companies.infrastructure.repository import SqlAlchemyCompanyRepository
from app.shared_kernel.infrastructure.db.session import company_session, control_session
from app.shared_kernel.infrastructure.payment.sandbox_gateway import SandboxPaymentGateway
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


def _get_two_active_branches(
    client: TestClient, owner_headers: dict[str, str]
) -> tuple[dict[str, str], dict[str, str]]:
    branches = [
        b
        for b in client.get("/api/admin/branches", headers=owner_headers).json()
        if b.get("is_active", True)
    ]
    assert len(branches) >= 2, "Expected at least 2 active seeded branches"
    return branches[0], branches[1]


def test_20_forced_rls_tables_and_cors_exposes_total_count(client: TestClient) -> None:
    kuro_token = login_as(client, "owner@kuro.dev")
    kuro_headers = {"Authorization": f"Bearer {kuro_token}", "X-Company-Slug": "kuro-group"}

    proof = client.get("/api/admin/isolation-proof", headers=kuro_headers)
    assert proof.status_code == 200, proof.text
    layer3 = proof.json()["layer_3_force_rls"]
    assert layer3["passed"] is True
    assert layer3["all_tables_forced"] is True
    tables = {t["table_name"]: t for t in layer3["tables"]}
    assert len(tables) >= 22
    for new_table in ("branch_inventory", "stock_transfers"):
        assert new_table in tables
        assert tables[new_table]["rls_enabled"] is True
        assert tables[new_table]["rls_forced"] is True

    # Verify volt-labs (6 subscribed modules, HRM unsubscribed) has >= 21 FORCE RLS tables
    volt_token = login_as(client, "owner@volt.dev")
    volt_headers = {"Authorization": f"Bearer {volt_token}", "X-Company-Slug": "volt-labs"}
    volt_proof = client.get("/api/admin/isolation-proof", headers=volt_headers)
    assert volt_proof.status_code == 200, volt_proof.text
    volt_layer3 = volt_proof.json()["layer_3_force_rls"]
    assert volt_layer3["all_tables_forced"] is True
    assert len(volt_layer3["tables"]) >= 21

    # Backfilled seeded products should appear in inventory matrix
    volt_inv = client.get("/api/admin/inventory", headers=volt_headers)
    assert volt_inv.status_code == 200, volt_inv.text
    assert len(volt_inv.json()) >= 2

    # Verify CORS exposes X-Total-Count header
    cors_resp = client.get(
        "/api/health/live",
        headers={"Origin": "http://kuro-group.localhost:3000"},
    )
    assert cors_resp.status_code == 200
    expose = cors_resp.headers.get("access-control-expose-headers", "")
    assert "X-Total-Count" in expose


def test_inventory_upsert_transfers_validation_and_branch_scope(client: TestClient) -> None:
    owner_token = login_as(client, "owner@kuro.dev")
    owner_headers = {"Authorization": f"Bearer {owner_token}", "X-Company-Slug": "kuro-group"}
    branch_a, branch_b = _get_two_active_branches(client, owner_headers)
    branch_a_id = branch_a["id"]
    branch_b_id = branch_b["id"]

    sku = f"INV-{uuid4().hex[:6].upper()}"
    seller_b_email = f"inv-seller-b-{uuid4().hex[:8]}@kuro.dev"
    seller_b_password = "TempSeller123!"
    seller_b_user_id: str | None = None
    product_id: str | None = None

    try:
        # 1. Create a temporary product -> should automatically appear in /api/admin/inventory
        prod_resp = client.post(
            "/api/admin/products",
            headers=owner_headers,
            json={
                "sku": sku,
                "name": "Multi-Branch Test Jacket",
                "description": "Inventory matrix test item",
                "branch_id": branch_a_id,
                "price_cents": 15000,
                "stock_qty": 4,
            },
        )
        assert prod_resp.status_code == 201, prod_resp.text
        product_id = prod_resp.json()["id"]

        inv_initial = client.get(
            f"/api/admin/inventory?product_id={product_id}",
            headers=owner_headers,
        )
        assert inv_initial.status_code == 200, inv_initial.text
        initial_rows = inv_initial.json()
        assert len(initial_rows) == 1
        assert initial_rows[0]["branch_id"] == branch_a_id
        assert initial_rows[0]["stock_qty"] == 4
        assert initial_rows[0]["sku"] == sku

        # 2. PUT /api/admin/inventory sets Branch A stock = 12 and syncs products.stock_qty
        upserted = client.put(
            "/api/admin/inventory",
            headers=owner_headers,
            json={
                "branch_id": branch_a_id,
                "product_id": product_id,
                "stock_qty": 12,
            },
        )
        assert upserted.status_code == 200, upserted.text
        up_body = upserted.json()
        assert up_body["branch_id"] == branch_a_id
        assert up_body["product_id"] == product_id
        assert up_body["stock_qty"] == 12
        assert up_body["branch_code"] == branch_a["code"]
        assert up_body["sku"] == sku

        products = client.get("/api/admin/products", headers=owner_headers).json()
        prod_row = next(p for p in products if p["id"] == product_id)
        assert prod_row["stock_qty"] == 12

        # 3. POST /api/admin/inventory/transfers transfers 5 units Branch A -> Branch B
        transfer = client.post(
            "/api/admin/inventory/transfers",
            headers=owner_headers,
            json={
                "product_id": product_id,
                "from_branch_id": branch_a_id,
                "to_branch_id": branch_b_id,
                "quantity": 5,
                "notes": "Rebalance Hanoi hub",
            },
        )
        assert transfer.status_code == 201, transfer.text
        tr_body = transfer.json()
        assert tr_body["product_id"] == product_id
        assert tr_body["sku"] == sku
        assert tr_body["from_branch_id"] == branch_a_id
        assert tr_body["to_branch_id"] == branch_b_id
        assert tr_body["quantity"] == 5
        assert tr_body["notes"] == "Rebalance Hanoi hub"
        assert tr_body["transferred_by_email"] == "owner@kuro.dev"

        # Verify Branch A has 7, Branch B has 5, total product stock remains 12
        inv_after = client.get(
            f"/api/admin/inventory?product_id={product_id}",
            headers=owner_headers,
        )
        assert inv_after.status_code == 200, inv_after.text
        qty_by_branch = {row["branch_id"]: row["stock_qty"] for row in inv_after.json()}
        assert qty_by_branch[branch_a_id] == 7
        assert qty_by_branch[branch_b_id] == 5

        products_after = client.get("/api/admin/products", headers=owner_headers).json()
        prod_row_after = next(p for p in products_after if p["id"] == product_id)
        assert prod_row_after["stock_qty"] == 12

        # Verify transfer recorded in GET /api/admin/inventory/transfers
        transfers_list = client.get(
            f"/api/admin/inventory/transfers?branch_id={branch_b_id}",
            headers=owner_headers,
        )
        assert transfers_list.status_code == 200, transfers_list.text
        matched = [t for t in transfers_list.json() if t["id"] == tr_body["id"]]
        assert len(matched) == 1
        assert matched[0]["from_branch_name"] == branch_a["name"]
        assert matched[0]["to_branch_name"] == branch_b["name"]

        # 4. Same-branch transfer -> 422
        same_branch = client.post(
            "/api/admin/inventory/transfers",
            headers=owner_headers,
            json={
                "product_id": product_id,
                "from_branch_id": branch_a_id,
                "to_branch_id": branch_a_id,
                "quantity": 1,
            },
        )
        assert same_branch.status_code == 422, same_branch.text

        # 5. Insufficient stock transfer (qty 999) -> 422
        insufficient = client.post(
            "/api/admin/inventory/transfers",
            headers=owner_headers,
            json={
                "product_id": product_id,
                "from_branch_id": branch_a_id,
                "to_branch_id": branch_b_id,
                "quantity": 999,
            },
        )
        assert insufficient.status_code == 422, insufficient.text

        # 6. Cross-branch seller scoped to Branch B attempting transfer FROM Branch A -> 403
        invite_resp = client.post(
            "/api/admin/team",
            headers=owner_headers,
            json={
                "email": seller_b_email,
                "full_name": "Branch B Scoped Seller",
                "password": seller_b_password,
                "role": "seller",
                "branch_id": branch_b_id,
            },
        )
        assert invite_resp.status_code == 201, invite_resp.text
        seller_b_user_id = invite_resp.json()["user_id"]

        seller_b_token = login_as(client, seller_b_email, seller_b_password)
        seller_b_headers = {
            "Authorization": f"Bearer {seller_b_token}",
            "X-Company-Slug": "kuro-group",
        }

        forbidden_transfer = client.post(
            "/api/admin/inventory/transfers",
            headers=seller_b_headers,
            json={
                "product_id": product_id,
                "from_branch_id": branch_a_id,
                "to_branch_id": branch_b_id,
                "quantity": 1,
            },
        )
        assert forbidden_transfer.status_code == 403, forbidden_transfer.text

        forbidden_upsert = client.put(
            "/api/admin/inventory",
            headers=seller_b_headers,
            json={
                "branch_id": branch_a_id,
                "product_id": product_id,
                "stock_qty": 99,
            },
        )
        assert forbidden_upsert.status_code == 403, forbidden_upsert.text

        # Seller B CAN list their own branch inventory and transfer OUT of Branch B
        seller_b_inv = client.get("/api/admin/inventory", headers=seller_b_headers)
        assert seller_b_inv.status_code == 200, seller_b_inv.text
        assert all(row["branch_id"] == branch_b_id for row in seller_b_inv.json())

        allowed_transfer = client.post(
            "/api/admin/inventory/transfers",
            headers=seller_b_headers,
            json={
                "product_id": product_id,
                "from_branch_id": branch_b_id,
                "to_branch_id": branch_a_id,
                "quantity": 2,
                "notes": "Return surplus to HQ",
            },
        )
        assert allowed_transfer.status_code == 201, allowed_transfer.text
        inv_final = client.get(
            f"/api/admin/inventory?product_id={product_id}",
            headers=owner_headers,
        ).json()
        final_by_branch = {row["branch_id"]: row["stock_qty"] for row in inv_final}
        assert final_by_branch[branch_a_id] == 9
        assert final_by_branch[branch_b_id] == 3
    finally:
        if seller_b_user_id:
            client.delete(f"/api/admin/team/{seller_b_user_id}", headers=owner_headers)
        with control_session() as conn:
            conn.execute(
                text("DELETE FROM public.users WHERE lower(email) = lower(:email)"),
                {"email": seller_b_email},
            )
        if product_id:
            client.delete(f"/api/admin/products/{product_id}", headers=owner_headers)


def test_commerce_order_and_full_refund_sync_branch_inventory(client: TestClient) -> None:
    owner_token = login_as(client, "owner@kuro.dev")
    owner_headers = {"Authorization": f"Bearer {owner_token}", "X-Company-Slug": "kuro-group"}
    branch_a, _branch_b = _get_two_active_branches(client, owner_headers)
    branch_a_id = branch_a["id"]

    sku = f"SYNC-{uuid4().hex[:6].upper()}"
    product_id: str | None = None
    order_id: str | None = None
    refund_id: str | None = None

    try:
        # Create product with stock 10 in Branch A
        prod_resp = client.post(
            "/api/admin/products",
            headers=owner_headers,
            json={
                "sku": sku,
                "name": "Order Sync Test Coat",
                "branch_id": branch_a_id,
                "price_cents": 10000,
                "stock_qty": 10,
            },
        )
        assert prod_resp.status_code == 201, prod_resp.text
        product_id = prod_resp.json()["id"]

        # Place storefront order for 3 units at Branch A -> Branch A inventory drops 10 -> 7
        order_resp = client.post(
            "/api/storefront/orders",
            headers={"X-Company-Slug": "kuro-group"},
            json={
                "branch_id": branch_a_id,
                "customer_name": "Inventory Sync Buyer",
                "customer_email": "sync-buyer@example.com",
                "items": [{"product_id": product_id, "quantity": 3}],
            },
        )
        assert order_resp.status_code == 201, order_resp.text
        order_data = order_resp.json()
        order_id = order_data["order_id"]

        inv_after_order = client.get(
            f"/api/admin/inventory?product_id={product_id}&branch_id={branch_a_id}",
            headers=owner_headers,
        ).json()
        assert len(inv_after_order) == 1
        assert inv_after_order[0]["stock_qty"] == 7

        # Pay order via signed sandbox webhook
        _send_signed_webhook(
            client,
            "kuro-group",
            {
                "event_type": "payment.succeeded",
                "flow_type": "order",
                "reference_id": order_id,
                "intent_id": order_data["intent_id"],
                "amount_cents": order_data["total_cents"],
                "idempotency_key": f"inv-sync-{order_id}",
            },
        )

        # Full refund with restock_items=True -> Branch A inventory restores 7 -> 10
        refund_resp = client.post(
            f"/api/admin/orders/{order_id}/refund",
            headers=owner_headers,
            json={
                "amount_cents": order_data["total_cents"],
                "reason": "Full refund restock sync test",
                "restock_items": True,
            },
        )
        assert refund_resp.status_code == 201, refund_resp.text
        refund_id = refund_resp.json()["refund"]["id"]

        inv_after_refund = client.get(
            f"/api/admin/inventory?product_id={product_id}&branch_id={branch_a_id}",
            headers=owner_headers,
        ).json()
        assert len(inv_after_refund) == 1
        assert inv_after_refund[0]["stock_qty"] == 10
    finally:
        ctx = SqlAlchemyCompanyRepository().get_active_company_by_slug("kuro-group")
        if order_id:
            with company_session(ctx) as conn:
                if refund_id:
                    conn.execute(
                        text("DELETE FROM journal_entries WHERE reference_id = :rid"),
                        {"rid": UUID(refund_id)},
                    )
                conn.execute(
                    text("DELETE FROM journal_entries WHERE reference_id = :oid"),
                    {"oid": UUID(order_id)},
                )
                conn.execute(
                    text("DELETE FROM payment_ledger WHERE reference_id = :oid"),
                    {"oid": UUID(order_id)},
                )
                conn.execute(
                    text("DELETE FROM orders WHERE id = :oid"),
                    {"oid": UUID(order_id)},
                )
            with control_session() as conn:
                conn.execute(
                    text("DELETE FROM public.commission_accruals WHERE order_id = :oid"),
                    {"oid": UUID(order_id)},
                )
                conn.execute(
                    text("DELETE FROM public.payment_webhook_events WHERE reference_id = :oid"),
                    {"oid": UUID(order_id)},
                )
        if product_id:
            client.delete(f"/api/admin/products/{product_id}", headers=owner_headers)


def test_order_branch_stock_validation_product_update_sync_and_inventory_search(
    client: TestClient,
) -> None:
    owner_token = login_as(client, "owner@kuro.dev")
    owner_headers = {"Authorization": f"Bearer {owner_token}", "X-Company-Slug": "kuro-group"}
    branch_a, branch_b = _get_two_active_branches(client, owner_headers)
    branch_a_id = branch_a["id"]
    branch_b_id = branch_b["id"]

    tag = uuid4().hex[:6].upper()
    sku = f"LOCK-{tag}"
    prod_name = f"BranchLock Vest {tag}"
    product_id: str | None = None
    order_id: str | None = None

    try:
        # 1. Create branch-scoped product on Branch A with stock_qty = 10
        prod_resp = client.post(
            "/api/admin/products",
            headers=owner_headers,
            json={
                "sku": sku,
                "name": prod_name,
                "branch_id": branch_a_id,
                "price_cents": 8000,
                "stock_qty": 10,
            },
        )
        assert prod_resp.status_code == 201, prod_resp.text
        product_id = prod_resp.json()["id"]

        # Transfer 7 units Branch A -> Branch B (Branch A = 3, Branch B = 7, total = 10)
        tr_resp = client.post(
            "/api/admin/inventory/transfers",
            headers=owner_headers,
            json={
                "product_id": product_id,
                "from_branch_id": branch_a_id,
                "to_branch_id": branch_b_id,
                "quantity": 7,
                "notes": "Split stock across branches",
            },
        )
        assert tr_resp.status_code == 201, tr_resp.text

        # 2. Ordering qty=5 from Branch A (which only has 3, even though total=10) MUST fail 422
        oversell = client.post(
            "/api/storefront/orders",
            headers={"X-Company-Slug": "kuro-group"},
            json={
                "branch_id": branch_a_id,
                "customer_name": "Oversell Tester",
                "customer_email": "oversell@example.test",
                "items": [{"product_id": product_id, "quantity": 5}],
            },
        )
        assert oversell.status_code == 422, oversell.text

        # Verify zero desync: Branch A still 3, Branch B still 7, product total still 10
        inv_check = client.get(
            f"/api/admin/inventory?product_id={product_id}",
            headers=owner_headers,
        ).json()
        by_branch = {r["branch_id"]: r["stock_qty"] for r in inv_check}
        assert by_branch[branch_a_id] == 3
        assert by_branch[branch_b_id] == 7
        prods = client.get(f"/api/admin/products?q={sku}", headers=owner_headers).json()
        assert prods[0]["stock_qty"] == 10

        # 3. Valid order of qty=2 at Branch A succeeds and decrements
        #    both Branch A (3->1) and total (10->8)
        ok_order = client.post(
            "/api/storefront/orders",
            headers={"X-Company-Slug": "kuro-group"},
            json={
                "branch_id": branch_a_id,
                "customer_name": "Valid Branch Buyer",
                "customer_email": "valid-branch@example.test",
                "items": [{"product_id": product_id, "quantity": 2}],
            },
        )
        assert ok_order.status_code == 201, ok_order.text
        order_id = ok_order.json()["order_id"]

        inv_after_order = client.get(
            f"/api/admin/inventory?product_id={product_id}",
            headers=owner_headers,
        ).json()
        by_branch_after = {r["branch_id"]: r["stock_qty"] for r in inv_after_order}
        assert by_branch_after[branch_a_id] == 1
        assert by_branch_after[branch_b_id] == 7
        prods_after = client.get(f"/api/admin/products?q={sku}", headers=owner_headers).json()
        assert prods_after[0]["stock_qty"] == 8

        # 4. PATCH /api/admin/products/{id} with stock_qty=15 on branch-scoped product
        #    must upsert Branch A branch_inventory to 15 and keep products.stock_qty = 15 + 7 = 22
        patch_resp = client.patch(
            f"/api/admin/products/{product_id}",
            headers=owner_headers,
            json={"stock_qty": 15},
        )
        assert patch_resp.status_code == 200, patch_resp.text
        assert patch_resp.json()["stock_qty"] == 22

        inv_after_patch = client.get(
            f"/api/admin/inventory?product_id={product_id}",
            headers=owner_headers,
        ).json()
        by_branch_patch = {r["branch_id"]: r["stock_qty"] for r in inv_after_patch}
        assert by_branch_patch[branch_a_id] == 15
        assert by_branch_patch[branch_b_id] == 7

        # 5. GET /api/admin/inventory?q=... filters by SKU, product name, and branch name
        by_sku = client.get(f"/api/admin/inventory?q={sku.lower()}", headers=owner_headers)
        assert by_sku.status_code == 200, by_sku.text
        assert len(by_sku.json()) == 2
        assert all(r["sku"] == sku for r in by_sku.json())

        by_name = client.get(
            f"/api/admin/inventory?q=BranchLock Vest {tag}",
            headers=owner_headers,
        )
        assert by_name.status_code == 200, by_name.text
        assert len(by_name.json()) == 2
        assert all(r["product_id"] == product_id for r in by_name.json())

        by_branch_name = client.get(
            f"/api/admin/inventory?product_id={product_id}&q={branch_b['name']}",
            headers=owner_headers,
        )
        assert by_branch_name.status_code == 200, by_branch_name.text
        assert len(by_branch_name.json()) == 1
        assert by_branch_name.json()[0]["branch_id"] == branch_b_id
    finally:
        if order_id:
            ctx = SqlAlchemyCompanyRepository().get_active_company_by_slug("kuro-group")
            with company_session(ctx) as conn:
                conn.execute(text("DELETE FROM orders WHERE id = :oid"), {"oid": UUID(order_id)})
        if product_id:
            client.delete(f"/api/admin/products/{product_id}", headers=owner_headers)
