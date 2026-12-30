from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.shared_kernel.domain.exceptions import AuthenticationError
from app.shared_kernel.infrastructure.config import get_settings
from app.shared_kernel.infrastructure.db.session import control_session
from app.shared_kernel.infrastructure.payment.sandbox_gateway import SandboxPaymentGateway
from app.shared_kernel.infrastructure.security.jwt_service import (
    create_customer_portal_token,
    decode_access_token,
    decode_customer_portal_token,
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


def test_customer_portal_jwt_token_use_isolation(client: TestClient) -> None:
    cust_tok = create_customer_portal_token("kuro-group", "Customer.One@Example.Test")
    company_slug, email = decode_customer_portal_token(cust_tok)
    assert company_slug == "kuro-group"
    assert email == "customer.one@example.test"

    with pytest.raises(AuthenticationError, match="Customer portal tokens cannot access admin"):
        decode_access_token(cust_tok)

    admin_tok = login_as(client, "owner@kuro.dev")
    with pytest.raises(AuthenticationError):
        decode_customer_portal_token(admin_tok)

    # Unexpected token_use (anything not in (None, "access")) must be rejected
    settings = get_settings()
    now = datetime.now(UTC)
    base_claims = {
        "sub": str(uuid4()),
        "email": "test@kuro.dev",
        "full_name": "Test User",
        "is_platform_admin": False,
        "memberships": {},
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=10)).timestamp()),
    }
    refresh_tok = str(
        jwt.encode({**base_claims, "token_use": "refresh"}, settings.jwt_secret, algorithm="HS256")
    )
    with pytest.raises(AuthenticationError):
        decode_access_token(refresh_tok)

    explicit_access_tok = str(
        jwt.encode({**base_claims, "token_use": "access"}, settings.jwt_secret, algorithm="HS256")
    )
    decoded_access = decode_access_token(explicit_access_tok)
    assert decoded_access.email == "test@kuro.dev"


def test_customer_portal_otp_orders_lookups_and_security_isolation(client: TestClient) -> None:
    hex_tag = uuid4().hex[:8]
    cust_a = f"cust-a-{hex_tag}@example.test"
    cust_b = f"cust-b-{hex_tag}@example.test"

    owner_token = login_as(client, "owner@kuro.dev")
    kuro_public = {"X-Company-Slug": "kuro-group"}
    volt_public = {"X-Company-Slug": "volt-labs"}
    kuro_owner = {"Authorization": f"Bearer {owner_token}", "X-Company-Slug": "kuro-group"}

    created_product_id: str | None = None

    try:
        # 1. Create a dedicated product and place + settle + partially refund 1 order for cust_a
        sku = f"CPORT-{hex_tag.upper()}"
        prod_resp = client.post(
            "/api/admin/products",
            headers=kuro_owner,
            json={
                "sku": sku,
                "name": f"Portal Jacket {hex_tag}",
                "description": "Customer portal test product",
                "price_cents": 4500,
                "stock_qty": 5,
            },
        )
        assert prod_resp.status_code == 201, prod_resp.text
        created_product_id = str(prod_resp.json()["id"])

        order_resp = client.post(
            "/api/storefront/orders",
            headers=kuro_public,
            json={
                "customer_name": "Customer Alpha",
                "customer_email": cust_a,
                "items": [{"product_id": created_product_id, "quantity": 1}],
            },
        )
        assert order_resp.status_code == 201, order_resp.text
        order_data = order_resp.json()
        order_id = str(order_data["order_id"])
        order_number = str(order_data["order_number"])

        _send_signed_webhook(
            client,
            "kuro-group",
            {
                "flow_type": "order",
                "reference_id": order_id,
                "intent_id": order_data["intent_id"],
                "event_type": "payment.succeeded",
                "idempotency_key": f"cport-ord-{uuid4()}",
            },
        )

        refund_resp = client.post(
            f"/api/admin/orders/{order_id}/refund",
            headers=kuro_owner,
            json={
                "amount_cents": 1000,
                "reason": "Partial loyalty credit",
                "restock_items": False,
            },
        )
        assert refund_resp.status_code == 201, refund_resp.text

        # 2. Place + settle 1 paid lookup AND 1 unpaid lookup for cust_a on kuro-group
        previews_resp = client.get("/api/public/lookup", headers=kuro_public)
        assert previews_resp.status_code == 200, previews_resp.text
        previews = previews_resp.json()
        assert len(previews) >= 1
        paid_record_code = str(previews[0]["record_code"])

        paid_lookup_resp = client.post(
            "/api/public/lookup/orders",
            headers=kuro_public,
            json={"record_code": paid_record_code, "requester_email": cust_a},
        )
        assert paid_lookup_resp.status_code == 201, paid_lookup_resp.text
        paid_lookup = paid_lookup_resp.json()

        _send_signed_webhook(
            client,
            "kuro-group",
            {
                "flow_type": "lookup",
                "reference_id": paid_lookup["lookup_order_id"],
                "intent_id": paid_lookup["intent_id"],
                "event_type": "payment.succeeded",
                "idempotency_key": f"cport-lkp-{uuid4()}",
            },
        )

        unpaid_lookup_resp = client.post(
            "/api/public/lookup/orders",
            headers=kuro_public,
            json={"record_code": paid_record_code, "requester_email": cust_a},
        )
        assert unpaid_lookup_resp.status_code == 201, unpaid_lookup_resp.text
        unpaid_lookup_id = str(unpaid_lookup_resp.json()["lookup_order_id"])

        # 3. Request OTP for cust_a
        req_a = client.post(
            "/api/public/customer/request-code",
            headers=kuro_public,
            json={"email": cust_a.upper()},
        )
        assert req_a.status_code == 200, req_a.text
        req_a_body = req_a.json()
        assert req_a_body["status"] == "sent"
        assert req_a_body["email"] == cust_a
        assert req_a_body["expires_in_seconds"] == 600
        otp_a = str(req_a_body["sandbox_otp_hint"])
        assert re.fullmatch(r"\d{6}", otp_a)

        # Verify OTP is stored SHA-256 hashed (never plaintext) in public.customer_otp_codes
        with control_session() as conn:
            otp_row = (
                conn.execute(
                    text(
                        "SELECT code_hash, consumed_at FROM public.customer_otp_codes "
                        "WHERE lower(email) = lower(:email) ORDER BY created_at DESC LIMIT 1"
                    ),
                    {"email": cust_a},
                )
                .mappings()
                .first()
            )
            assert otp_row is not None
            assert str(otp_row["code_hash"]) != otp_a
            assert re.fullmatch(r"[0-9a-f]{64}", str(otp_row["code_hash"]))
            assert otp_row["consumed_at"] is None

        # Wrong OTP -> 401
        wrong_code = "000000" if otp_a != "000000" else "999999"
        bad_verify = client.post(
            "/api/public/customer/verify",
            headers=kuro_public,
            json={"email": cust_a, "code": wrong_code},
        )
        assert bad_verify.status_code == 401

        # 4. Verify OTP -> 200 with customer_token
        ver_a = client.post(
            "/api/public/customer/verify",
            headers=kuro_public,
            json={"email": cust_a, "code": otp_a},
        )
        assert ver_a.status_code == 200, ver_a.text
        ver_a_body = ver_a.json()
        token_a = str(ver_a_body["customer_token"])
        assert token_a
        assert ver_a_body["email"] == cust_a
        assert ver_a_body["company_slug"] == "kuro-group"

        # 5. Replay same OTP a second time -> 401 (single-use verified!)
        replay_a = client.post(
            "/api/public/customer/verify",
            headers=kuro_public,
            json={"email": cust_a, "code": otp_a},
        )
        assert replay_a.status_code == 401

        # 6. Present customer_token to GET /api/admin/dashboard -> 401 (admin isolation!)
        admin_attempt = client.get(
            "/api/admin/dashboard",
            headers={"Authorization": f"Bearer {token_a}", "X-Company-Slug": "kuro-group"},
        )
        assert admin_attempt.status_code == 401

        # Also verify missing token & admin token on customer endpoints -> 401
        assert client.get("/api/public/customer/orders", headers=kuro_public).status_code == 401
        assert client.get("/api/public/customer/orders", headers=kuro_owner).status_code == 401

        # 7. Present kuro-group customer_token with X-Company-Slug: volt-labs -> 403
        cross_orders = client.get(
            "/api/public/customer/orders",
            headers={**volt_public, "X-Customer-Token": token_a},
        )
        assert cross_orders.status_code == 403

        cross_lookups = client.get(
            "/api/public/customer/lookups",
            headers={**volt_public, "Authorization": f"Bearer {token_a}"},
        )
        assert cross_lookups.status_code == 403

        # 8. GET /api/public/customer/orders returns cust_a's order with items & refunds
        orders_a_resp = client.get(
            "/api/public/customer/orders",
            headers={**kuro_public, "X-Customer-Token": token_a},
        )
        assert orders_a_resp.status_code == 200, orders_a_resp.text
        orders_a = orders_a_resp.json()
        assert len(orders_a) == 1
        fetched_order = orders_a[0]
        assert set(fetched_order.keys()) == {
            "id",
            "order_number",
            "branch_name",
            "status",
            "payment_status",
            "total_cents",
            "refunded_cents",
            "currency",
            "created_at",
            "items",
            "refunds",
        }
        assert "commission_cents" not in fetched_order
        assert "notes" not in fetched_order
        assert fetched_order["id"] == order_id
        assert fetched_order["order_number"] == order_number
        assert fetched_order["branch_name"]
        assert len(fetched_order["items"]) == 1
        assert fetched_order["items"][0]["sku"] == sku
        assert fetched_order["items"][0]["quantity"] == 1
        assert len(fetched_order["refunds"]) == 1
        fetched_refund = fetched_order["refunds"][0]
        assert set(fetched_refund.keys()) == {"amount_cents", "reason", "created_at"}
        assert "commission_reversal_cents" not in fetched_refund
        assert "restock_items" not in fetched_refund
        assert "refunded_by_email" not in fetched_refund
        assert fetched_refund["amount_cents"] == 1000

        # Bearer header also works
        orders_a_bearer = client.get(
            "/api/public/customer/orders",
            headers={**kuro_public, "Authorization": f"Bearer {token_a}"},
        )
        assert orders_a_bearer.status_code == 200
        assert len(orders_a_bearer.json()) == 1

        # 9. GET /api/public/customer/lookups returns only paid lookup with unlocked details
        lookups_a_resp = client.get(
            "/api/public/customer/lookups",
            headers={**kuro_public, "X-Customer-Token": token_a},
        )
        assert lookups_a_resp.status_code == 200, lookups_a_resp.text
        lookups_a = lookups_a_resp.json()
        assert len(lookups_a) == 1
        fetched_lookup = lookups_a[0]
        assert fetched_lookup["id"] == str(paid_lookup["lookup_order_id"])
        assert fetched_lookup["id"] != unpaid_lookup_id
        assert fetched_lookup["record_code"] == paid_record_code
        assert isinstance(fetched_lookup["details"], dict)
        assert fetched_lookup["unlocked_at"] is not None
        for expected_key in (
            "id",
            "record_code",
            "category",
            "subject_name",
            "status_badge",
            "summary",
            "details",
            "fee_cents",
            "unlocked_at",
            "created_at",
        ):
            assert expected_key in fetched_lookup

        # 10. Request & verify OTP for cust_b -> returns [] for both orders and lookups
        req_b = client.post(
            "/api/public/customer/request-code",
            headers=kuro_public,
            json={"email": cust_b},
        )
        assert req_b.status_code == 200, req_b.text
        otp_b = str(req_b.json()["sandbox_otp_hint"])

        ver_b = client.post(
            "/api/public/customer/verify",
            headers=kuro_public,
            json={"email": cust_b, "code": otp_b},
        )
        assert ver_b.status_code == 200, ver_b.text
        token_b = str(ver_b.json()["customer_token"])

        orders_b_resp = client.get(
            "/api/public/customer/orders",
            headers={**kuro_public, "X-Customer-Token": token_b},
        )
        assert orders_b_resp.status_code == 200
        assert orders_b_resp.json() == []

        lookups_b_resp = client.get(
            "/api/public/customer/lookups",
            headers={**kuro_public, "X-Customer-Token": token_b},
        )
        assert lookups_b_resp.status_code == 200
        assert lookups_b_resp.json() == []

        # 11. Expired OTP is rejected with 401
        req_exp = client.post(
            "/api/public/customer/request-code",
            headers=kuro_public,
            json={"email": cust_b},
        )
        assert req_exp.status_code == 200, req_exp.text
        otp_exp = str(req_exp.json()["sandbox_otp_hint"])
        with control_session() as conn:
            conn.execute(
                text(
                    "UPDATE public.customer_otp_codes "
                    "SET expires_at = NOW() - INTERVAL '1 minute' "
                    "WHERE lower(email) = lower(:email) AND consumed_at IS NULL"
                ),
                {"email": cust_b},
            )
        ver_exp = client.post(
            "/api/public/customer/verify",
            headers=kuro_public,
            json={"email": cust_b, "code": otp_exp},
        )
        assert ver_exp.status_code == 401
    finally:
        with control_session() as conn:
            conn.execute(
                text(
                    "DELETE FROM public.customer_otp_codes "
                    "WHERE lower(email) IN (lower(:email_a), lower(:email_b))"
                ),
                {"email_a": cust_a, "email_b": cust_b},
            )
        if created_product_id:
            client.delete(f"/api/admin/products/{created_product_id}", headers=kuro_owner)


def test_customer_otp_prior_invalidation_and_sandbox_hint_gating(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    test_email = f"otp-gate-{uuid4().hex[:8]}@example.test"
    kuro_public = {"X-Company-Slug": "kuro-group"}

    try:
        # 1. Request OTP #1, then immediately request OTP #2 -> OTP #1 must be invalidated
        req1 = client.post(
            "/api/public/customer/request-code",
            headers=kuro_public,
            json={"email": test_email},
        )
        assert req1.status_code == 200, req1.text
        otp1 = str(req1.json()["sandbox_otp_hint"])

        req2 = client.post(
            "/api/public/customer/request-code",
            headers=kuro_public,
            json={"email": test_email},
        )
        assert req2.status_code == 200, req2.text
        otp2 = str(req2.json()["sandbox_otp_hint"])

        # Prior unconsumed OTP #1 must fail with 401 (unless randomly identical, rare 1e-6)
        if otp1 != otp2:
            old_verify = client.post(
                "/api/public/customer/verify",
                headers=kuro_public,
                json={"email": test_email, "code": otp1},
            )
            assert old_verify.status_code == 401, old_verify.text

        # Latest OTP #2 succeeds
        new_verify = client.post(
            "/api/public/customer/verify",
            headers=kuro_public,
            json={"email": test_email, "code": otp2},
        )
        assert new_verify.status_code == 200, new_verify.text

        # 2. When ALLOW_SANDBOX_OTP_HINT=false, response MUST omit sandbox_otp_hint
        monkeypatch.setenv("ALLOW_SANDBOX_OTP_HINT", "false")
        get_settings.cache_clear()
        req_prod = client.post(
            "/api/public/customer/request-code",
            headers=kuro_public,
            json={"email": test_email},
        )
        assert req_prod.status_code == 200, req_prod.text
        prod_body = req_prod.json()
        assert prod_body["status"] == "sent"
        assert prod_body["email"] == test_email
        assert "sandbox_otp_hint" not in prod_body
    finally:
        monkeypatch.delenv("ALLOW_SANDBOX_OTP_HINT", raising=False)
        get_settings.cache_clear()
        with control_session() as conn:
            conn.execute(
                text("DELETE FROM public.customer_otp_codes WHERE lower(email) = lower(:email)"),
                {"email": test_email},
            )
