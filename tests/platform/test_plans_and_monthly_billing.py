from __future__ import annotations

import json
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import text

from app.platform.billing.infrastructure.repository import current_billing_month
from app.platform.companies.infrastructure.repository import SqlAlchemyCompanyRepository
from app.shared_kernel.infrastructure.db.session import control_session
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


def test_monthly_1pct_commission_with_refund_reversal_and_owner_settlement(
    client: TestClient,
) -> None:
    # Ensure repeatability across repeated local pytest runs against a persistent Postgres
    month = current_billing_month()
    with control_session() as conn:
        conn.execute(
            text(
                "UPDATE public.commission_accruals SET invoice_id = NULL "
                "WHERE billing_month = :bm AND company_id = ("
                "  SELECT id FROM public.companies WHERE slug = 'kuro-group'"
                ")"
            ),
            {"bm": month},
        )
        conn.execute(
            text(
                "DELETE FROM public.monthly_commission_invoices "
                "WHERE billing_month = :bm AND company_id = ("
                "  SELECT id FROM public.companies WHERE slug = 'kuro-group'"
                ")"
            ),
            {"bm": month},
        )

    owner_token = login_as(client, "owner@kuro.dev")
    headers = {"Authorization": f"Bearer {owner_token}", "X-Company-Slug": "kuro-group"}

    portal = client.get("/api/portal", headers={"X-Company-Slug": "kuro-group"}).json()
    branch_id = portal["branches"][0]["id"]
    p1 = portal["products"][0]
    p2 = portal["products"][1]

    # 1. Order 1 ($245.00) -> PAID (+1% accrual = $2.45)
    o1 = client.post(
        "/api/storefront/orders",
        headers={"X-Company-Slug": "kuro-group"},
        json={
            "branch_id": branch_id,
            "customer_name": "Buyer One",
            "customer_email": "buyer1@example.test",
            "items": [{"product_id": p1["id"], "quantity": 1}],
        },
    ).json()
    r1 = _send_signed_webhook(
        client,
        "kuro-group",
        {
            "flow_type": "order",
            "reference_id": o1["order_id"],
            "intent_id": o1["intent_id"],
            "event_type": "payment.succeeded",
            "idempotency_key": f"ord1-{uuid4()}",
        },
    )
    assert r1["payment_status"] == "paid"
    assert r1["platform_commission_1pct_cents"] == round(o1["total_cents"] * 0.01)

    # 2. Order 2 -> PAID then REFUNDED (must reverse -1% accrual so company isn't overcharged)
    o2 = client.post(
        "/api/storefront/orders",
        headers={"X-Company-Slug": "kuro-group"},
        json={
            "branch_id": branch_id,
            "customer_name": "Buyer Two",
            "customer_email": "buyer2@example.test",
            "items": [{"product_id": p2["id"], "quantity": 1}],
        },
    ).json()
    _send_signed_webhook(
        client,
        "kuro-group",
        {
            "flow_type": "order",
            "reference_id": o2["order_id"],
            "intent_id": o2["intent_id"],
            "event_type": "payment.succeeded",
            "idempotency_key": f"ord2-pay-{uuid4()}",
        },
    )
    _send_signed_webhook(
        client,
        "kuro-group",
        {
            "flow_type": "order",
            "reference_id": o2["order_id"],
            "intent_id": o2["intent_id"],
            "event_type": "payment.refunded",
            "idempotency_key": f"ord2-ref-{uuid4()}",
        },
    )

    # 3. Trigger 1st-of-month close -> issues official 1% monthly invoice
    inv = client.post("/api/admin/billing/close-month", headers=headers, json={}).json()
    assert inv["status"] == "issued"
    assert inv["due_date"].endswith("-01")
    assert inv["refunds_cents"] >= o2["total_cents"]
    assert inv["commission_due_cents"] == round(inv["net_sales_cents"] * 0.01)

    # 4. Company Owner clicks Pay -> settles invoice & posts clearing double-entry journal
    paid = client.post(f"/api/admin/billing/invoices/{inv['id']}/pay", headers=headers)
    assert paid.status_code == 200, paid.text
    assert paid.json()["invoice"]["status"] == "paid"

    # 5. Accounting Trial Balance must stay strictly balanced (Debit == Credit)
    tb = client.get("/api/admin/accounting/trial-balance", headers=headers).json()
    assert tb["balanced"] is True
    assert tb["total_debit_cents"] == tb["total_credit_cents"] > 0


def test_subscription_module_entitlement_gate_and_upgrade(client: TestClient) -> None:
    # Reset volt-labs to Growth plan without HRM so test is repeatable across runs
    repo = SqlAlchemyCompanyRepository()
    volt = repo.get_active_company_by_slug("volt-labs")
    repo.switch_subscription_plan(volt.company_id, "growth")
    with control_session() as conn:
        conn.execute(
            text(
                "DELETE FROM public.company_module_subscriptions "
                "WHERE company_id = :cid AND module_code = 'hrm'"
            ),
            {"cid": volt.company_id},
        )
        active_mods = [
            str(r)
            for r in conn.execute(
                text(
                    "SELECT module_code FROM public.company_module_subscriptions "
                    "WHERE company_id = :cid AND status = 'active' ORDER BY module_code"
                ),
                {"cid": volt.company_id},
            )
            .scalars()
            .all()
        ]
        conn.execute(
            text(
                "UPDATE public.company_subscriptions "
                "SET enabled_modules = CAST(:mods AS jsonb) WHERE company_id = :cid"
            ),
            {"mods": json.dumps(active_mods), "cid": volt.company_id},
        )

    try:
        # volt-labs starts on Growth plan without HRM -> 402 Payment Required
        volt_owner = login_as(client, "owner@volt.dev")
        headers = {"Authorization": f"Bearer {volt_owner}", "X-Company-Slug": "volt-labs"}

        blocked = client.get("/api/admin/hrm/employees", headers=headers)
        assert blocked.status_code == 402

        # Pay Platform Subscription upgrade to Enterprise -> updates branch limit & 30% discount,
        # does NOT auto-unlock unsubscribed HRM module!
        res = _send_signed_webhook(
            client,
            "volt-labs",
            {
                "flow_type": "subscription",
                "reference_id": str(uuid4()),
                "intent_id": f"pi_sub_{str(uuid4())[:8]}",
                "plan_code": "enterprise",
                "event_type": "payment.succeeded",
                "idempotency_key": f"sub-upg-{uuid4()}",
            },
        )
        assert res["status"] == "processed"
        billing_after_upg = client.get("/api/admin/billing", headers=headers).json()
        assert billing_after_upg["plan_code"] == "enterprise"
        assert billing_after_upg["max_branches"] == 50
        assert billing_after_upg["module_discount_pct"] == 30
        assert client.get("/api/admin/hrm/employees", headers=headers).status_code == 402

        # Explicitly subscribe HRM a-la-carte -> triggers msb_owner migration & unlocks HRM!
        sub_hrm = client.post("/api/admin/billing/modules/hrm/subscribe", headers=headers)
        assert sub_hrm.status_code == 200, sub_hrm.text
        assert sub_hrm.json()["effective_price_cents"] == 2450  # 30% off $35.00
        unlocked = client.get("/api/admin/hrm/employees", headers=headers)
        assert unlocked.status_code == 200
    finally:
        repo.switch_subscription_plan(volt.company_id, "growth")
        with control_session() as conn:
            conn.execute(
                text(
                    "DELETE FROM public.company_module_subscriptions "
                    "WHERE company_id = :cid AND module_code = 'hrm'"
                ),
                {"cid": volt.company_id},
            )
            active_mods = [
                str(r)
                for r in conn.execute(
                    text(
                        "SELECT module_code FROM public.company_module_subscriptions "
                        "WHERE company_id = :cid AND status = 'active' ORDER BY module_code"
                    ),
                    {"cid": volt.company_id},
                )
                .scalars()
                .all()
            ]
            conn.execute(
                text(
                    "UPDATE public.company_subscriptions "
                    "SET enabled_modules = CAST(:mods AS jsonb) WHERE company_id = :cid"
                ),
                {"mods": json.dumps(active_mods), "cid": volt.company_id},
            )
