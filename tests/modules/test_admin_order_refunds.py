from __future__ import annotations

import json
from datetime import UTC, datetime
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from sqlalchemy import text

from app.platform.billing.infrastructure.repository import calculate_commission_cents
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
                "code": f"RF-{str(uuid4())[:4].upper()}",
                "name": "Temp Refund Branch B",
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


def test_admin_order_full_and_partial_refunds_interlocking(client: TestClient) -> None:
    owner_token = login_as(client, "owner@kuro.dev")
    owner_headers = {"Authorization": f"Bearer {owner_token}", "X-Company-Slug": "kuro-group"}
    acct_token = login_as(client, "accountant@kuro.dev")
    acct_headers = {"Authorization": f"Bearer {acct_token}", "X-Company-Slug": "kuro-group"}

    branch_a, branch_b, temp_branch_id = _ensure_two_active_branches(client, owner_headers)
    branch_a_id = branch_a["id"]
    branch_b_id = branch_b["id"]

    seller_b_email = f"refund-seller-b-{uuid4().hex[:8]}@kuro.dev"
    seller_b_password = "TempSeller123!"
    seller_b_user_id: str | None = None
    current_month = datetime.now(UTC).date().strftime("%Y-%m")

    created_product_id: str | None = None
    created_order_ids: list[str] = []
    created_journal_ref_ids: list[str] = []

    try:
        # Create a dedicated product on Branch A with known stock & price
        initial_stock = 10
        unit_price_cents = 10000  # $100.00 -> qty 2 = $200.00 (20000 cents)
        prod_resp = client.post(
            "/api/admin/products",
            headers=owner_headers,
            json={
                "sku": f"RFD-{uuid4().hex[:6].upper()}",
                "name": "Refundable Pro Kit",
                "branch_id": branch_a_id,
                "price_cents": unit_price_cents,
                "stock_qty": initial_stock,
            },
        )
        assert prod_resp.status_code == 201, prod_resp.text
        created_product_id = prod_resp.json()["id"]

        # Place an order (qty=2, total_cents=20000) on Branch A
        order_resp = client.post(
            "/api/storefront/orders",
            headers={"X-Company-Slug": "kuro-group"},
            json={
                "branch_id": branch_a_id,
                "customer_name": "Refund Test Buyer",
                "customer_email": "refund-buyer@example.test",
                "items": [{"product_id": created_product_id, "quantity": 2}],
            },
        )
        assert order_resp.status_code == 201, order_resp.text
        order_data = order_resp.json()
        order_id = order_data["order_id"]
        total_cents = int(order_data["total_cents"])
        assert total_cents == 20000
        created_order_ids.append(order_id)
        created_journal_ref_ids.append(order_id)

        # Verify stock decremented from 10 -> 8
        prods_after_order = client.get(
            f"/api/admin/products?branch_id={branch_a_id}",
            headers=owner_headers,
        ).json()
        prod_now = next(p for p in prods_after_order if p["id"] == created_product_id)
        assert prod_now["stock_qty"] == initial_stock - 2

        # Verify list_orders includes refunded_cents == 0
        orders_list = client.get(
            f"/api/admin/orders?branch_id={branch_a_id}", headers=owner_headers
        ).json()
        order_in_list = next(o for o in orders_list if o["id"] == order_id)
        assert order_in_list["refunded_cents"] == 0

        # 1. Unpaid order refund must return 422
        unpaid_ref = client.post(
            f"/api/admin/orders/{order_id}/refund",
            headers=owner_headers,
            json={"amount_cents": 5000, "reason": "Customer changed mind"},
        )
        assert unpaid_ref.status_code == 422, unpaid_ref.text

        # Missing order returns 404 on both endpoints
        missing_id = str(uuid4())
        assert (
            client.post(
                f"/api/admin/orders/{missing_id}/refund",
                headers=owner_headers,
                json={"amount_cents": 1000, "reason": "Missing order test"},
            ).status_code
            == 404
        )
        assert (
            client.get(
                f"/api/admin/orders/{missing_id}/refunds",
                headers=owner_headers,
            ).status_code
            == 404
        )

        # 2. Settle the order via HMAC webhook -> paid
        settled = _send_signed_webhook(
            client,
            "kuro-group",
            {
                "flow_type": "order",
                "reference_id": order_id,
                "intent_id": order_data["intent_id"],
                "event_type": "payment.succeeded",
                "idempotency_key": f"refund-settle-{uuid4()}",
            },
        )
        assert settled["payment_status"] == "paid"

        # 3. Locked accounting period pre-check -> 422 with zero partial mutation
        lock_resp = client.post(
            "/api/admin/accounting/period-locks",
            headers=acct_headers,
            json={"period_month": current_month},
        )
        assert lock_resp.status_code == 201, lock_resp.text

        locked_ref = client.post(
            f"/api/admin/orders/{order_id}/refund",
            headers=owner_headers,
            json={"amount_cents": 5000, "reason": "Blocked by period lock"},
        )
        assert locked_ref.status_code == 422, locked_ref.text
        assert current_month in locked_ref.text

        # Verify order was NOT mutated while period was locked
        orders_after_lock = client.get(
            f"/api/admin/orders?branch_id={branch_a_id}", headers=owner_headers
        ).json()
        order_after_lock = next(o for o in orders_after_lock if o["id"] == order_id)
        assert order_after_lock["refunded_cents"] == 0
        assert order_after_lock["payment_status"] == "paid"
        assert (
            client.get(f"/api/admin/orders/{order_id}/refunds", headers=owner_headers).json() == []
        )

        # Unlock period so refunds can proceed
        unlock_resp = client.delete(
            f"/api/admin/accounting/period-locks/{current_month}",
            headers=acct_headers,
        )
        assert unlock_resp.status_code == 204, unlock_resp.text

        # 4. Partial refund (half of total_cents) -> 201
        half_cents = total_cents // 2
        expected_half_comm = calculate_commission_cents(half_cents)
        partial_resp = client.post(
            f"/api/admin/orders/{order_id}/refund",
            headers=owner_headers,
            json={
                "amount_cents": half_cents,
                "reason": "Partial adjustment for damaged box",
                "restock_items": False,
            },
        )
        assert partial_resp.status_code == 201, partial_resp.text
        partial_body = partial_resp.json()
        created_journal_ref_ids.append(partial_body["refund"]["id"])

        assert partial_body["order"]["id"] == order_id
        assert partial_body["order"]["payment_status"] == "partially_refunded"
        assert partial_body["order"]["status"] == "paid"
        assert partial_body["order"]["total_cents"] == total_cents
        assert partial_body["order"]["refunded_cents"] == half_cents
        assert partial_body["commission_reversal_cents"] == expected_half_comm
        assert partial_body["refund"]["amount_cents"] == half_cents
        assert partial_body["refund"]["commission_reversal_cents"] == expected_half_comm
        assert partial_body["refund"]["restock_items"] is False
        assert partial_body["refund"]["refunded_by_email"] == "owner@kuro.dev"

        # Verify balanced journal posted
        journal = partial_body["journal"]
        assert journal["total_debit_cents"] == journal["total_credit_cents"]
        assert journal["total_debit_cents"] == half_cents + expected_half_comm

        # Verify billing accrual recorded negative refund_reversal
        billing = client.get("/api/admin/billing", headers=owner_headers).json()
        assert any(
            a["order_number"] == order_data["order_number"]
            and a["entry_type"] == "refund_reversal"
            and a["gross_amount_cents"] == -half_cents
            and a["commission_cents"] == -expected_half_comm
            for a in billing["recent_accruals"]
        )

        # Verify refund listed in GET /api/admin/orders/{id}/refunds
        refunds_list = client.get(f"/api/admin/orders/{order_id}/refunds", headers=owner_headers)
        assert refunds_list.status_code == 200, refunds_list.text
        listed = refunds_list.json()
        assert len(listed) == 1
        assert listed[0]["id"] == partial_body["refund"]["id"]
        assert listed[0]["order_id"] == order_id
        assert listed[0]["branch_id"] == branch_a_id
        assert listed[0]["amount_cents"] == half_cents
        assert listed[0]["commission_reversal_cents"] == expected_half_comm

        # Verify list_orders reflects updated refunded_cents
        orders_mid = client.get(
            f"/api/admin/orders?branch_id={branch_a_id}", headers=owner_headers
        ).json()
        order_mid = next(o for o in orders_mid if o["id"] == order_id)
        assert order_mid["refunded_cents"] == half_cents
        assert order_mid["payment_status"] == "partially_refunded"

        # Verify dashboard counts partially_refunded order with net revenue (total - refunded)
        dash_mid = client.get("/api/admin/dashboard", headers=owner_headers).json()
        assert dash_mid["metrics"]["paid_order_count"] >= 1
        assert dash_mid["metrics"]["revenue_cents"] >= total_cents - half_cents

        # 5. Attempt over-refund (remaining + 1) -> 422
        remaining = total_cents - half_cents
        over_ref = client.post(
            f"/api/admin/orders/{order_id}/refund",
            headers=owner_headers,
            json={"amount_cents": remaining + 1, "reason": "Over-refund attempt"},
        )
        assert over_ref.status_code == 422, over_ref.text

        # 6. Cross-branch seller scoped to Branch B gets 403 on Branch A order
        invited = client.post(
            "/api/admin/team",
            headers=owner_headers,
            json={
                "email": seller_b_email,
                "full_name": "Branch B Seller",
                "password": seller_b_password,
                "role": "seller",
                "branch_id": branch_b_id,
            },
        )
        assert invited.status_code == 201, invited.text
        seller_b_user_id = invited.json()["user_id"]

        seller_b_token = login_as(client, seller_b_email, seller_b_password)
        seller_b_headers = {
            "Authorization": f"Bearer {seller_b_token}",
            "X-Company-Slug": "kuro-group",
        }

        cross_ref = client.post(
            f"/api/admin/orders/{order_id}/refund",
            headers=seller_b_headers,
            json={"amount_cents": 1000, "reason": "Cross-branch unauthorized refund"},
        )
        assert cross_ref.status_code == 403, cross_ref.text

        cross_list = client.get(
            f"/api/admin/orders/{order_id}/refunds",
            headers=seller_b_headers,
        )
        assert cross_list.status_code == 403, cross_list.text

        # 7. Final refund (remaining, restock_items=True) -> 201, full refund + restock
        final_resp = client.post(
            f"/api/admin/orders/{order_id}/refund",
            headers=owner_headers,
            json={
                "amount_cents": remaining,
                "reason": "Full return received at warehouse",
                "restock_items": True,
            },
        )
        assert final_resp.status_code == 201, final_resp.text
        final_body = final_resp.json()
        created_journal_ref_ids.append(final_body["refund"]["id"])

        assert final_body["order"]["payment_status"] == "refunded"
        assert final_body["order"]["status"] == "refunded"
        assert final_body["order"]["refunded_cents"] == total_cents
        assert final_body["refund"]["restock_items"] is True
        assert final_body["commission_reversal_cents"] == calculate_commission_cents(remaining)
        assert (
            final_body["journal"]["total_debit_cents"]
            == final_body["journal"]["total_credit_cents"]
        )

        # Verify stock_qty restored cleanly back to initial_stock (10)
        prods_after_restock = client.get(
            f"/api/admin/products?branch_id={branch_a_id}",
            headers=owner_headers,
        ).json()
        prod_restocked = next(p for p in prods_after_restock if p["id"] == created_product_id)
        assert prod_restocked["stock_qty"] == initial_stock

        # Verify refunds list has 2 entries ordered by created_at DESC
        refunds_final = client.get(
            f"/api/admin/orders/{order_id}/refunds", headers=owner_headers
        ).json()
        assert len(refunds_final) == 2
        assert refunds_final[0]["id"] == final_body["refund"]["id"]
        assert refunds_final[1]["id"] == partial_body["refund"]["id"]

        # Already fully refunded order cannot be refunded again -> 422
        extra_ref = client.post(
            f"/api/admin/orders/{order_id}/refund",
            headers=owner_headers,
            json={"amount_cents": 100, "reason": "Duplicate refund after full"},
        )
        assert extra_ref.status_code == 422, extra_ref.text

        # Webhook payment.refunded on an already fully refunded order -> 422
        dup_webhook_payload = {
            "flow_type": "order",
            "reference_id": order_id,
            "intent_id": order_data["intent_id"],
            "event_type": "payment.refunded",
            "idempotency_key": f"refund-webhook-dup-{uuid4()}",
        }
        dup_raw = json.dumps(dup_webhook_payload).encode("utf-8")
        dup_sig = SandboxPaymentGateway().sign_webhook_payload(dup_raw)
        dup_webhook_resp = client.post(
            "/api/payments/webhook",
            headers={"X-Company-Slug": "kuro-group", "X-Sandbox-Signature": dup_sig},
            content=dup_raw,
        )
        assert dup_webhook_resp.status_code == 422, dup_webhook_resp.text

        # Cancelled order cannot be refunded even if previously paid -> 422
        cancel_order_resp = client.post(
            "/api/storefront/orders",
            headers={"X-Company-Slug": "kuro-group"},
            json={
                "branch_id": branch_a_id,
                "customer_name": "Cancelled Order Buyer",
                "customer_email": "cancel-buyer@example.test",
                "items": [{"product_id": created_product_id, "quantity": 1}],
            },
        )
        assert cancel_order_resp.status_code == 201, cancel_order_resp.text
        cancel_order = cancel_order_resp.json()
        cancel_order_id = cancel_order["order_id"]
        created_order_ids.append(cancel_order_id)
        created_journal_ref_ids.append(cancel_order_id)

        _send_signed_webhook(
            client,
            "kuro-group",
            {
                "flow_type": "order",
                "reference_id": cancel_order_id,
                "intent_id": cancel_order["intent_id"],
                "event_type": "payment.succeeded",
                "idempotency_key": f"cancel-settle-{uuid4()}",
            },
        )
        cancel_patch = client.patch(
            f"/api/admin/orders/{cancel_order_id}/status",
            headers=owner_headers,
            json={"status": "cancelled", "notes": "Cancelled before fulfillment"},
        )
        assert cancel_patch.status_code == 200, cancel_patch.text

        cancel_ref = client.post(
            f"/api/admin/orders/{cancel_order_id}/refund",
            headers=owner_headers,
            json={"amount_cents": 1000, "reason": "Should fail on cancelled order"},
        )
        assert cancel_ref.status_code == 422, cancel_ref.text
        assert "cancelled" in cancel_ref.text.lower()

        # Trial balance stays strictly balanced
        tb = client.get("/api/admin/accounting/trial-balance", headers=owner_headers).json()
        assert tb["balanced"] is True
        assert tb["total_debit_cents"] == tb["total_credit_cents"]
    finally:
        # Ensure current month period lock is never left behind
        client.delete(
            f"/api/admin/accounting/period-locks/{current_month}",
            headers=acct_headers,
        )
        ctx = SqlAlchemyCompanyRepository().get_active_company_by_slug("kuro-group")
        with company_session(ctx) as conn:
            for ref_id in created_journal_ref_ids:
                conn.execute(
                    text("DELETE FROM journal_entries WHERE reference_id = :rid"),
                    {"rid": UUID(ref_id)},
                )
            for oid in created_order_ids:
                conn.execute(
                    text("DELETE FROM payment_ledger WHERE reference_id = :oid"),
                    {"oid": UUID(oid)},
                )
                conn.execute(
                    text("DELETE FROM orders WHERE id = :oid"),
                    {"oid": UUID(oid)},
                )
        with control_session() as conn:
            for oid in created_order_ids:
                conn.execute(
                    text("DELETE FROM public.commission_accruals WHERE order_id = :oid"),
                    {"oid": UUID(oid)},
                )
                conn.execute(
                    text("DELETE FROM public.payment_webhook_events WHERE reference_id = :oid"),
                    {"oid": UUID(oid)},
                )
        if created_product_id:
            client.delete(f"/api/admin/products/{created_product_id}", headers=owner_headers)
        if seller_b_user_id:
            client.delete(f"/api/admin/team/{seller_b_user_id}", headers=owner_headers)
        _cleanup_user_by_email(seller_b_email)
        if temp_branch_id:
            with company_session(ctx) as conn:
                conn.execute(
                    text("DELETE FROM branches WHERE id = :id"),
                    {"id": UUID(temp_branch_id)},
                )
