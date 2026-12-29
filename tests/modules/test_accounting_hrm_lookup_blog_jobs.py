from __future__ import annotations

import json
from uuid import uuid4

from fastapi.testclient import TestClient

from app.shared_kernel.infrastructure.payment.sandbox_gateway import SandboxPaymentGateway
from tests.conftest import login_as


def test_accounting_double_entry_hrm_paid_lookup_blog_and_jobs(client: TestClient) -> None:
    owner = login_as(client, "owner@kuro.dev")
    acct = login_as(client, "accountant@kuro.dev")
    owner_h = {"Authorization": f"Bearer {owner}", "X-Company-Slug": "kuro-group"}
    acct_h = {"Authorization": f"Bearer {acct}", "X-Company-Slug": "kuro-group"}

    # 1. Accounting rejects unbalanced journal (422) and accepts balanced journal (201)
    unbal = client.post(
        "/api/admin/accounting/journals",
        headers=acct_h,
        json={
            "description": "Unbalanced test",
            "lines": [
                {"account_code": "1120", "debit_cents": 500, "credit_cents": 0},
                {"account_code": "4000", "debit_cents": 0, "credit_cents": 400},
            ],
        },
    )
    assert unbal.status_code == 422

    bal = client.post(
        "/api/admin/accounting/journals",
        headers=acct_h,
        json={
            "description": "Opening capital deposit",
            "lines": [
                {"account_code": "1120", "debit_cents": 10000, "credit_cents": 0},
                {"account_code": "4000", "debit_cents": 0, "credit_cents": 10000},
            ],
        },
    )
    assert bal.status_code == 201

    # 2. HRM creates branch employee
    emp_code = f"EMP-{str(uuid4())[:5].upper()}"
    emp = client.post(
        "/api/admin/hrm/employees",
        headers=owner_h,
        json={
            "employee_code": emp_code,
            "full_name": "Tuan Tran",
            "email": "tuan@kuro.dev",
            "department": "Retail Ops",
            "job_title": "Store Lead",
            "monthly_salary_cents": 180000,
        },
    )
    assert emp.status_code == 201

    # 3. Paid Lookup flow -> End-user pays $2.50 -> unlocks verified details
    previews = client.get("/api/public/lookup", headers={"X-Company-Slug": "kuro-group"}).json()
    rec_code = previews[0]["record_code"]
    lo = client.post(
        "/api/public/lookup/orders",
        headers={"X-Company-Slug": "kuro-group"},
        json={"record_code": rec_code, "requester_email": "auditor@client.test"},
    )
    assert lo.status_code == 201
    lookup_order = lo.json()
    raw = json.dumps(
        {
            "flow_type": "lookup",
            "reference_id": lookup_order["lookup_order_id"],
            "intent_id": lookup_order["intent_id"],
            "event_type": "payment.succeeded",
            "idempotency_key": f"lkp-{uuid4()}",
        }
    ).encode("utf-8")
    sig = SandboxPaymentGateway().sign_webhook_payload(raw)
    unlocked = client.post(
        "/api/payments/webhook",
        headers={"X-Company-Slug": "kuro-group", "X-Sandbox-Signature": sig},
        content=raw,
    )
    assert unlocked.status_code == 200
    assert unlocked.json()["unlocked_record"]["record_code"] == rec_code

    # 4. Blog CMS embeds into public portal
    post_slug = f"release-{str(uuid4())[:5]}"
    created_post = client.post(
        "/api/admin/blog",
        headers=owner_h,
        json={
            "slug": post_slug,
            "title": "Q4 Multi-Branch Expansion",
            "excerpt": "Opening Da Nang & Hanoi hubs.",
            "content_md": "Full story here.",
            "author_name": "Minh Le",
        },
    )
    assert created_post.status_code == 201
    portal = client.get("/api/portal", headers={"X-Company-Slug": "kuro-group"}).json()
    assert any(p["slug"] == post_slug for p in portal["blog_posts"])

    # 5. Async Jobs CSV Import + DLQ + Order Export
    sku = f"MOD-{str(uuid4())[:5].upper()}"
    ok_csv = (
        f"sku,name,description,price_cents,stock_qty\n{sku},Modular Coat,CSV,18900,9\n".encode()
    )
    bad_csv = b"sku,name,description,price_cents,stock_qty\n,Corrupt,Bad,-1,1\n"
    assert (
        client.post(
            "/api/admin/jobs/import-products",
            headers=owner_h,
            files={"file": ("ok.csv", ok_csv, "text/csv")},
        ).status_code
        == 202
    )
    assert (
        client.post(
            "/api/admin/jobs/import-products",
            headers=owner_h,
            files={"file": ("bad.csv", bad_csv, "text/csv")},
        ).status_code
        == 202
    )
    exp = client.post("/api/admin/jobs/export-orders", headers=owner_h)
    assert exp.status_code == 202
    proc = client.post("/api/admin/jobs/process", headers=owner_h).json()
    assert len(proc["processed"]) >= 2
    assert len(proc["dead_lettered"]) >= 1
