from __future__ import annotations

from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from sqlalchemy import text

from app.platform.companies.infrastructure.repository import SqlAlchemyCompanyRepository
from app.shared_kernel.domain.constants import PaymentStatus
from app.shared_kernel.infrastructure.db.session import company_session, control_session
from tests.conftest import login_as


def _delete_kuro_journals(entry_ids: list[str]) -> None:
    if not entry_ids:
        return
    ctx = SqlAlchemyCompanyRepository().get_active_company_by_slug("kuro-group")
    with company_session(ctx) as conn:
        for eid in entry_ids:
            conn.execute(text("DELETE FROM journal_entries WHERE id = :id"), {"id": UUID(eid)})


def test_isolation_proof_verifies_all_18_forced_rls_tables_and_coa(client: TestClient) -> None:
    assert PaymentStatus.PARTIALLY_REFUNDED.value == "partially_refunded"

    kuro_token = login_as(client, "owner@kuro.dev")
    kuro_headers = {"Authorization": f"Bearer {kuro_token}", "X-Company-Slug": "kuro-group"}

    proof = client.get("/api/admin/isolation-proof", headers=kuro_headers)
    assert proof.status_code == 200, proof.text
    body = proof.json()
    layer3 = body["layer_3_force_rls"]
    assert layer3["passed"] is True
    assert layer3["all_tables_forced"] is True
    tables = {t["table_name"]: t for t in layer3["tables"]}
    assert len(tables) >= 20
    for new_table in ("order_refunds", "payroll_runs", "accounting_period_locks"):
        assert new_table in tables
        assert tables[new_table]["rls_enabled"] is True
        assert tables[new_table]["rls_forced"] is True

    # Verify volt-labs (second existing company) was also upgraded to >= 20 FORCE RLS tables
    volt_token = login_as(client, "owner@volt.dev")
    volt_headers = {"Authorization": f"Bearer {volt_token}", "X-Company-Slug": "volt-labs"}
    volt_proof = client.get("/api/admin/isolation-proof", headers=volt_headers)
    assert volt_proof.status_code == 200, volt_proof.text
    volt_layer3 = volt_proof.json()["layer_3_force_rls"]
    assert volt_layer3["all_tables_forced"] is True
    assert len(volt_layer3["tables"]) >= 20

    # Verify new Chart of Accounts codes (2200, 3100, 5300) were seeded
    tb = client.get("/api/admin/accounting/trial-balance", headers=kuro_headers)
    assert tb.status_code == 200, tb.text
    codes = {row["code"]: row for row in tb.json()["trial_balance"]}
    assert codes["2200"]["account_type"] == "liability"
    assert codes["3100"]["account_type"] == "equity"
    assert codes["5300"]["account_type"] == "expense"

    # Verify orders.refunded_cents column exists via company_session
    ctx = SqlAlchemyCompanyRepository().get_active_company_by_slug("kuro-group")
    with company_session(ctx) as conn:
        col = conn.execute(
            text(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = :schema AND table_name = 'orders' "
                "AND column_name = 'refunded_cents'"
            ),
            {"schema": ctx.schema_name},
        ).first()
        assert col is not None


def test_financial_statements_balanced_and_filtered(client: TestClient) -> None:
    acct_token = login_as(client, "accountant@kuro.dev")
    acct_headers = {"Authorization": f"Bearer {acct_token}", "X-Company-Slug": "kuro-group"}
    owner_token = login_as(client, "owner@kuro.dev")
    owner_headers = {"Authorization": f"Bearer {owner_token}", "X-Company-Slug": "kuro-group"}
    seller_token = login_as(client, "seller@kuro.dev")
    seller_headers = {"Authorization": f"Bearer {seller_token}", "X-Company-Slug": "kuro-group"}

    # Seller lacks ACCOUNTING_READ -> 403
    assert client.get("/api/admin/accounting/statements", headers=seller_headers).status_code == 403

    # Unfiltered statements are balanced
    unfiltered = client.get("/api/admin/accounting/statements", headers=acct_headers)
    assert unfiltered.status_code == 200, unfiltered.text
    unfiltered_body = unfiltered.json()
    bs = unfiltered_body["balance_sheet"]
    assert bs["balanced"] is True
    assert bs["total_assets_cents"] == (
        bs["total_liabilities_cents"] + bs["total_equity_plus_net_income_cents"]
    )

    branches = client.get("/api/admin/branches", headers=owner_headers).json()
    hq_id = next(b["id"] for b in branches if b["is_headquarters"])

    created_ids: list[str] = []
    try:
        entries = [
            {
                "branch_id": hq_id,
                "description": "Test revenue May 2023",
                "entry_date": "2023-05-10",
                "lines": [
                    {"account_code": "1120", "debit_cents": 50000, "credit_cents": 0},
                    {"account_code": "4000", "debit_cents": 0, "credit_cents": 50000},
                ],
            },
            {
                "branch_id": hq_id,
                "description": "Test contra-revenue refund May 2023",
                "entry_date": "2023-05-12",
                "lines": [
                    {"account_code": "4900", "debit_cents": 5000, "credit_cents": 0},
                    {"account_code": "1120", "debit_cents": 0, "credit_cents": 5000},
                ],
            },
            {
                "branch_id": hq_id,
                "description": "Test payroll accrual May 2023",
                "entry_date": "2023-05-20",
                "lines": [
                    {"account_code": "5300", "debit_cents": 12000, "credit_cents": 0},
                    {"account_code": "2200", "debit_cents": 0, "credit_cents": 12000},
                ],
            },
            {
                "branch_id": hq_id,
                "description": "Test equity injection May 2023",
                "entry_date": "2023-05-25",
                "lines": [
                    {"account_code": "1120", "debit_cents": 100000, "credit_cents": 0},
                    {"account_code": "3100", "debit_cents": 0, "credit_cents": 100000},
                ],
            },
        ]
        for payload in entries:
            resp = client.post("/api/admin/accounting/journals", headers=acct_headers, json=payload)
            assert resp.status_code == 201, resp.text
            created_ids.append(resp.json()["id"])

        stmt = client.get(
            "/api/admin/accounting/statements",
            headers=acct_headers,
            params={"branch_id": hq_id, "date_from": "2023-05-01", "date_to": "2023-05-31"},
        )
        assert stmt.status_code == 200, stmt.text
        data = stmt.json()
        assert data["branch_id"] == hq_id
        assert data["date_from"] == "2023-05-01"
        assert data["date_to"] == "2023-05-31"

        pnl = data["profit_and_loss"]
        rev_by_code = {a["code"]: a for a in pnl["revenue_accounts"]}
        assert rev_by_code["4000"]["balance_cents"] == 50000
        assert rev_by_code["4900"]["balance_cents"] == -5000
        assert pnl["total_revenue_cents"] == 45000
        assert pnl["total_expense_cents"] == 12000
        assert pnl["net_income_cents"] == 33000

        bs_filtered = data["balance_sheet"]
        assert bs_filtered["total_assets_cents"] == 145000
        assert bs_filtered["total_liabilities_cents"] == 12000
        assert bs_filtered["total_equity_cents"] == 100000
        assert bs_filtered["net_income_cents"] == 33000
        assert bs_filtered["total_equity_plus_net_income_cents"] == 133000
        assert bs_filtered["balanced"] is True
        assert bs_filtered["total_assets_cents"] == (
            bs_filtered["total_liabilities_cents"]
            + bs_filtered["total_equity_plus_net_income_cents"]
        )

        # Trial balance also supports date_from / date_to
        tb = client.get(
            "/api/admin/accounting/trial-balance",
            headers=acct_headers,
            params={"branch_id": hq_id, "date_from": "2023-05-01", "date_to": "2023-05-31"},
        )
        assert tb.status_code == 200, tb.text
        tb_data = tb.json()
        assert tb_data["balanced"] is True
        assert tb_data["total_debit_cents"] == 167000
        assert tb_data["total_credit_cents"] == 167000

        # Invalid date range returns 422
        bad_range = client.get(
            "/api/admin/accounting/statements",
            headers=acct_headers,
            params={"date_from": "2023-06-01", "date_to": "2023-05-01"},
        )
        assert bad_range.status_code == 422
    finally:
        _delete_kuro_journals(created_ids)


def test_accounting_period_locks_block_journal_postings(client: TestClient) -> None:
    acct_token = login_as(client, "accountant@kuro.dev")
    acct_headers = {"Authorization": f"Bearer {acct_token}", "X-Company-Slug": "kuro-group"}
    seller_token = login_as(client, "seller@kuro.dev")
    seller_headers = {"Authorization": f"Bearer {seller_token}", "X-Company-Slug": "kuro-group"}

    # RBAC checks
    assert (
        client.get("/api/admin/accounting/period-locks", headers=seller_headers).status_code == 403
    )
    assert (
        client.post(
            "/api/admin/accounting/period-locks",
            headers=seller_headers,
            json={"period_month": "2024-06"},
        ).status_code
        == 403
    )

    # Validation check on invalid period_month (POST & DELETE)
    assert (
        client.post(
            "/api/admin/accounting/period-locks",
            headers=acct_headers,
            json={"period_month": "2024-13"},
        ).status_code
        == 422
    )
    assert (
        client.delete(
            "/api/admin/accounting/period-locks/2024-13",
            headers=acct_headers,
        ).status_code
        == 422
    )

    created_ids: list[str] = []
    try:
        # Lock 2024-06 -> 201
        locked = client.post(
            "/api/admin/accounting/period-locks",
            headers=acct_headers,
            json={"period_month": "2024-06"},
        )
        assert locked.status_code == 201, locked.text
        lock_body = locked.json()
        assert lock_body["period_month"] == "2024-06"
        assert lock_body["locked_by_email"] == "accountant@kuro.dev"
        assert "id" in lock_body
        assert "locked_at" in lock_body

        # Duplicate lock -> 409
        dup = client.post(
            "/api/admin/accounting/period-locks",
            headers=acct_headers,
            json={"period_month": "2024-06"},
        )
        assert dup.status_code == 409, dup.text

        # List locks includes 2024-06
        listed = client.get("/api/admin/accounting/period-locks", headers=acct_headers)
        assert listed.status_code == 200, listed.text
        assert any(item["period_month"] == "2024-06" for item in listed.json())

        # Attempt to post journal in locked month 2024-06 -> 422
        blocked = client.post(
            "/api/admin/accounting/journals",
            headers=acct_headers,
            json={
                "description": "Blocked entry in locked period",
                "entry_date": "2024-06-15",
                "lines": [
                    {"account_code": "1120", "debit_cents": 1000, "credit_cents": 0},
                    {"account_code": "4000", "debit_cents": 0, "credit_cents": 1000},
                ],
            },
        )
        assert blocked.status_code == 422, blocked.text
        assert "2024-06" in blocked.text

        # Unlock 2024-06 -> 204
        unlocked = client.delete("/api/admin/accounting/period-locks/2024-06", headers=acct_headers)
        assert unlocked.status_code == 204, unlocked.text

        # Unlock again -> 404
        missing = client.delete("/api/admin/accounting/period-locks/2024-06", headers=acct_headers)
        assert missing.status_code == 404, missing.text

        # Posting in 2024-06 succeeds after unlock
        posted = client.post(
            "/api/admin/accounting/journals",
            headers=acct_headers,
            json={
                "description": "Allowed entry after unlock",
                "entry_date": "2024-06-15",
                "lines": [
                    {"account_code": "1120", "debit_cents": 1000, "credit_cents": 0},
                    {"account_code": "4000", "debit_cents": 0, "credit_cents": 1000},
                ],
            },
        )
        assert posted.status_code == 201, posted.text
        created_ids.append(posted.json()["id"])
    finally:
        client.delete("/api/admin/accounting/period-locks/2024-06", headers=acct_headers)
        _delete_kuro_journals(created_ids)


def test_financial_statements_enforces_branch_scope(client: TestClient) -> None:
    owner_token = login_as(client, "owner@kuro.dev")
    owner_headers = {"Authorization": f"Bearer {owner_token}", "X-Company-Slug": "kuro-group"}

    branches = client.get("/api/admin/branches", headers=owner_headers).json()
    active_branches = [b for b in branches if b["is_active"]]
    assert len(active_branches) >= 2
    branch_a_id = active_branches[0]["id"]
    branch_b_id = active_branches[1]["id"]

    mgr_email = f"acct-scope-{uuid4().hex[:8]}@kuro.dev"
    mgr_password = "TempScope123!"
    mgr_user_id: str | None = None
    try:
        invited = client.post(
            "/api/admin/team",
            headers=owner_headers,
            json={
                "email": mgr_email,
                "full_name": "Branch Scoped Reader",
                "password": mgr_password,
                "role": "branch_manager",
                "branch_id": branch_a_id,
            },
        )
        assert invited.status_code == 201, invited.text
        mgr_user_id = invited.json()["user_id"]

        mgr_token = login_as(client, mgr_email, mgr_password)
        mgr_headers = {"Authorization": f"Bearer {mgr_token}", "X-Company-Slug": "kuro-group"}

        # Omitting branch_id auto-scopes to branch_a_id
        own_stmt = client.get("/api/admin/accounting/statements", headers=mgr_headers)
        assert own_stmt.status_code == 200, own_stmt.text
        assert own_stmt.json()["branch_id"] == branch_a_id
        assert own_stmt.json()["balance_sheet"]["balanced"] is True

        # Requesting another branch returns 403
        other_stmt = client.get(
            "/api/admin/accounting/statements",
            headers=mgr_headers,
            params={"branch_id": branch_b_id},
        )
        assert other_stmt.status_code == 403
    finally:
        if mgr_user_id:
            client.delete(f"/api/admin/team/{mgr_user_id}", headers=owner_headers)
        with control_session() as conn:
            conn.execute(
                text("DELETE FROM public.users WHERE lower(email) = lower(:email)"),
                {"email": mgr_email},
            )
