from __future__ import annotations

from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from sqlalchemy import text

from app.platform.billing.infrastructure.repository import SqlAlchemyBillingRepository
from app.platform.companies.infrastructure.repository import SqlAlchemyCompanyRepository
from app.shared_kernel.infrastructure.db.session import company_session, control_session
from tests.conftest import login_as


def _cleanup_test_billing_month(
    company_slug: str,
    billing_month: str,
    invoice_id: str | None = None,
) -> None:
    ctx = SqlAlchemyCompanyRepository().get_active_company_by_slug(company_slug)
    inv_ids: list[UUID] = []
    if invoice_id:
        inv_ids.append(UUID(invoice_id))

    with control_session() as conn:
        rows = (
            conn.execute(
                text(
                    "SELECT id FROM public.monthly_commission_invoices "
                    "WHERE company_id = :cid AND billing_month = :bm"
                ),
                {"cid": ctx.company_id, "bm": billing_month},
            )
            .mappings()
            .all()
        )
        for r in rows:
            uid = UUID(str(r["id"]))
            if uid not in inv_ids:
                inv_ids.append(uid)

        conn.execute(
            text(
                "DELETE FROM public.commission_accruals "
                "WHERE company_id = :cid AND billing_month = :bm"
            ),
            {"cid": ctx.company_id, "bm": billing_month},
        )
        for uid in inv_ids:
            conn.execute(
                text("DELETE FROM public.payment_webhook_events WHERE reference_id = :rid"),
                {"rid": uid},
            )
        conn.execute(
            text(
                "DELETE FROM public.monthly_commission_invoices "
                "WHERE company_id = :cid AND billing_month = :bm"
            ),
            {"cid": ctx.company_id, "bm": billing_month},
        )

    if inv_ids:
        with company_session(ctx) as conn:
            for uid in inv_ids:
                conn.execute(
                    text("DELETE FROM journal_entries WHERE reference_id = :rid"),
                    {"rid": uid},
                )
                conn.execute(
                    text("DELETE FROM payment_ledger WHERE reference_id = :rid"),
                    {"rid": uid},
                )


def test_platform_billing_overdue_dunning_printable_idor_and_payment(
    client: TestClient,
) -> None:
    test_month = "2024-03"
    _cleanup_test_billing_month("kuro-group", test_month)

    platform_token = login_as(client, "platform@nexus.dev")
    platform_headers = {"Authorization": f"Bearer {platform_token}"}

    kuro_owner_token = login_as(client, "owner@kuro.dev")
    kuro_headers = {
        "Authorization": f"Bearer {kuro_owner_token}",
        "X-Company-Slug": "kuro-group",
    }

    kuro_seller_token = login_as(client, "seller@kuro.dev")
    kuro_seller_headers = {
        "Authorization": f"Bearer {kuro_seller_token}",
        "X-Company-Slug": "kuro-group",
    }

    volt_owner_token = login_as(client, "owner@volt.dev")
    volt_headers = {
        "Authorization": f"Bearer {volt_owner_token}",
        "X-Company-Slug": "volt-labs",
    }

    inv_id: str | None = None
    try:
        ctx = SqlAlchemyCompanyRepository().get_active_company_by_slug("kuro-group")
        branches = client.get("/api/admin/branches", headers=kuro_headers).json()
        branch_id = UUID(branches[0]["id"])
        branch_name = str(branches[0]["name"])

        # Seed accruals for 2024-03: $500.00 sale + $100.00 refund -> $400.00 net, $4.00 fee
        repo = SqlAlchemyBillingRepository()
        repo.record_commission_accrual(
            company_id=ctx.company_id,
            branch_id=branch_id,
            branch_name=branch_name,
            order_id=uuid4(),
            order_number="ORD-DUNNING-01",
            entry_type="sale",
            gross_amount_cents=50_000,
            billing_month=test_month,
        )
        repo.record_commission_accrual(
            company_id=ctx.company_id,
            branch_id=branch_id,
            branch_name=branch_name,
            order_id=uuid4(),
            order_number="ORD-DUNNING-02",
            entry_type="refund_reversal",
            gross_amount_cents=10_000,
            billing_month=test_month,
        )

        # 1. Generate monthly invoice for 2024-03 -> issued, due_date = 2024-04-01
        gen_resp = client.post(
            "/api/admin/billing/close-month",
            headers=kuro_headers,
            json={"billing_month": test_month},
        )
        assert gen_resp.status_code == 200, gen_resp.text
        inv = gen_resp.json()
        inv_id = str(inv["id"])
        assert inv["status"] == "issued"
        assert inv["due_date"] == "2024-04-01"
        assert inv["gross_sales_cents"] == 50_000
        assert inv["refunds_cents"] == 10_000
        assert inv["net_sales_cents"] == 40_000
        assert inv["commission_due_cents"] == 400

        # Non-platform admin cannot invoke mark-overdue -> 403
        forbidden_dunning = client.post(
            "/api/platform/billing/mark-overdue",
            headers=kuro_headers,
            json={"as_of_date": "2024-04-05"},
        )
        assert forbidden_dunning.status_code == 403

        # On due_date itself (2024-04-01), due_date < cutoff is False -> NOT marked overdue yet
        same_day = client.post(
            "/api/platform/billing/mark-overdue",
            headers=platform_headers,
            json={"as_of_date": "2024-04-01"},
        )
        assert same_day.status_code == 200, same_day.text
        assert all(i["id"] != inv_id for i in same_day.json()["invoices"])

        # 2. Mark overdue as_of_date = 2024-04-05 -> 200, overdue_count >= 1, status == "overdue"
        dunning_resp = client.post(
            "/api/platform/billing/mark-overdue",
            headers=platform_headers,
            json={"as_of_date": "2024-04-05"},
        )
        assert dunning_resp.status_code == 200, dunning_resp.text
        dunning_body = dunning_resp.json()
        assert dunning_body["overdue_count"] >= 1
        matched = [i for i in dunning_body["invoices"] if i["id"] == inv_id]
        assert len(matched) == 1
        assert matched[0]["status"] == "overdue"

        # Running mark-overdue again does not double-mark an already overdue invoice
        dunning_repeat = client.post(
            "/api/platform/billing/mark-overdue",
            headers=platform_headers,
            json={"as_of_date": "2024-04-05"},
        )
        assert dunning_repeat.status_code == 200, dunning_repeat.text
        assert all(i["id"] != inv_id for i in dunning_repeat.json()["invoices"])

        # 3. Verify overdue invoice is counted in Platform outstanding & Company dashboard unpaid
        overview = client.get("/api/platform/overview", headers=platform_headers)
        assert overview.status_code == 200, overview.text
        assert overview.json()["revenue"]["commission_outstanding_cents"] >= 400

        dashboard = client.get("/api/admin/dashboard", headers=kuro_headers)
        assert dashboard.status_code == 200, dashboard.text
        assert dashboard.json()["billing_summary"]["unpaid_invoices"] >= 1

        # 4. Printable HTML invoice for owner@kuro.dev -> 200 text/html with number & OVERDUE
        printable = client.get(
            f"/api/admin/billing/invoices/{inv_id}/printable",
            headers=kuro_headers,
        )
        assert printable.status_code == 200, printable.text
        assert "text/html" in printable.headers["content-type"]
        assert (
            printable.headers.get("content-security-policy")
            == "default-src 'none'; style-src 'unsafe-inline'"
        )
        html_body = printable.text
        assert "<!DOCTYPE html>" in html_body
        assert "@media print" in html_body
        assert inv["invoice_number"] in html_body
        assert "OVERDUE" in html_body
        assert ctx.name in html_body
        assert branch_name in html_body
        assert "$500.00" in html_body
        assert "$100.00" in html_body
        assert "$400.00" in html_body
        assert "$4.00" in html_body

        # Seller without COMPANY_BILLING permission -> 403
        seller_print = client.get(
            f"/api/admin/billing/invoices/{inv_id}/printable",
            headers=kuro_seller_headers,
        )
        assert seller_print.status_code == 403

        # 5. Cross-company IDOR check: owner@volt.dev requesting kuro-group invoice -> 404
        idor_resp = client.get(
            f"/api/admin/billing/invoices/{inv_id}/printable",
            headers=volt_headers,
        )
        assert idor_resp.status_code == 404

        # Non-existent invoice -> 404
        missing_resp = client.get(
            f"/api/admin/billing/invoices/{uuid4()}/printable",
            headers=kuro_headers,
        )
        assert missing_resp.status_code == 404

        # 6. Owner pays the OVERDUE invoice -> 200, transitions cleanly to "paid"
        pay_resp = client.post(
            f"/api/admin/billing/invoices/{inv_id}/pay",
            headers=kuro_headers,
        )
        assert pay_resp.status_code == 200, pay_resp.text
        pay_body = pay_resp.json()
        assert pay_body["status"] == "processed"
        assert pay_body["invoice"]["status"] == "paid"
        assert pay_body["invoice"]["paid_at"] is not None

        # Printable HTML now reflects PAID status
        printable_paid = client.get(
            f"/api/admin/billing/invoices/{inv_id}/printable",
            headers=kuro_headers,
        )
        assert printable_paid.status_code == 200
        assert "PAID" in printable_paid.text

        # Paid invoice cannot be overwritten by re-running close-month -> 422
        regen_paid = client.post(
            "/api/admin/billing/close-month",
            headers=kuro_headers,
            json={"billing_month": test_month},
        )
        assert regen_paid.status_code == 422

        # Accounting trial balance remains balanced
        tb = client.get("/api/admin/accounting/trial-balance", headers=kuro_headers).json()
        assert tb["balanced"] is True
        assert tb["total_debit_cents"] == tb["total_credit_cents"]
    finally:
        _cleanup_test_billing_month("kuro-group", test_month, inv_id)


def test_render_printable_invoice_html_escapes_xss_payloads() -> None:
    repo = SqlAlchemyBillingRepository()
    invoice = {
        "id": str(uuid4()),
        "invoice_number": 'INV-<script>alert("xss")</script>',
        "company_id": str(uuid4()),
        "billing_month": "2024-03<img src=x onerror=alert(1)>",
        "due_date": '2024-04-01" onclick="evil()',
        "gross_sales_cents": 123_45,
        "refunds_cents": 23_45,
        "net_sales_cents": 100_00,
        "commission_rate_bps": 100,
        "commission_due_cents": 1_00,
        "status": "overdue<b>bad</b>",
        "branch_breakdown": [
            {
                "branch_id": str(uuid4()),
                "branch_name": "<script>steal()</script> & Co",
                "net_sales_cents": 100_00,
                "commission_cents": 1_00,
            },
            {
                "branch_id": str(uuid4()),
                "branch_name": None,
                "net_sales_cents": 0,
                "commission_cents": 0,
            },
        ],
        "paid_at": None,
    }

    html_doc = repo.render_printable_invoice_html(
        invoice=invoice,
        company_name='<script>alert("company")</script>',
        company_slug='evil"><img src=x onerror=alert(2)>',
    )

    assert "<script>" not in html_doc
    assert "<img " not in html_doc
    assert 'onclick="evil()' not in html_doc
    assert "&lt;script&gt;alert(&quot;company&quot;)&lt;/script&gt;" in html_doc
    assert "&lt;script&gt;steal()&lt;/script&gt; &amp; Co" in html_doc
    assert "&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;" in html_doc
    assert "<td>Branch</td>" in html_doc
    assert "<td>None</td>" not in html_doc
