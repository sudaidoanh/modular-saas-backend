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


def _cleanup_payroll_for_months(months: list[str]) -> None:
    ctx = SqlAlchemyCompanyRepository().get_active_company_by_slug("kuro-group")
    with company_session(ctx) as conn:
        for pm in months:
            rows = (
                conn.execute(
                    text("SELECT id, journal_entry_id FROM payroll_runs WHERE pay_month = :pm"),
                    {"pm": pm},
                )
                .mappings()
                .all()
            )
            je_ids = [UUID(str(r["journal_entry_id"])) for r in rows]
            conn.execute(text("DELETE FROM payroll_runs WHERE pay_month = :pm"), {"pm": pm})
            for je_id in je_ids:
                conn.execute(text("DELETE FROM journal_entries WHERE id = :id"), {"id": je_id})


def _list_all_branch_employees(
    client: TestClient, headers: dict[str, str], branch_id: str
) -> list[dict[str, object]]:
    items: list[dict[str, object]] = []
    page = 1
    page_size = 200
    while True:
        resp = client.get(
            "/api/admin/hrm/employees",
            headers=headers,
            params={"branch_id": branch_id, "page": page, "page_size": page_size},
        )
        assert resp.status_code == 200, resp.text
        batch = resp.json()
        items.extend(batch)
        total_count = int(resp.headers.get("X-Total-Count", str(len(items))))
        if not batch or len(items) >= total_count:
            break
        page += 1
    return items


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
                "code": f"PR-{str(uuid4())[:4].upper()}",
                "name": "Temp Payroll Branch B",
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
    hq = next((b for b in branches if b.get("is_headquarters")), branches[0])
    other = next(b for b in branches if b["id"] != hq["id"])
    return hq, other, created_branch_id


def test_hrm_monthly_payroll_run_accounting_locks_and_branch_scope(client: TestClient) -> None:
    owner_token = login_as(client, "owner@kuro.dev")
    owner_headers = {"Authorization": f"Bearer {owner_token}", "X-Company-Slug": "kuro-group"}
    acct_token = login_as(client, "accountant@kuro.dev")
    acct_headers = {"Authorization": f"Bearer {acct_token}", "X-Company-Slug": "kuro-group"}
    seller_token = login_as(client, "seller@kuro.dev")
    seller_headers = {"Authorization": f"Bearer {seller_token}", "X-Company-Slug": "kuro-group"}

    pay_month_ok = "2025-11"
    pay_month_locked = "2025-10"

    # Ensure clean slate before starting
    _cleanup_payroll_for_months([pay_month_ok, pay_month_locked])
    client.delete(
        f"/api/admin/accounting/period-locks/{pay_month_locked}",
        headers=acct_headers,
    )

    hq_branch, branch_b, temp_branch_b_id = _ensure_two_active_branches(client, owner_headers)
    hq_id = hq_branch["id"]
    branch_b_id = branch_b["id"]

    bm_email = f"payroll-bm-b-{uuid4().hex[:8]}@kuro.dev"
    bm_password = "TempPayroll123!"
    bm_user_id: str | None = None
    empty_branch_id: str | None = None

    try:
        # RBAC: seller lacks HRM_READ / HRM_WRITE -> 403
        assert client.get("/api/admin/hrm/payroll", headers=seller_headers).status_code == 403
        assert (
            client.post(
                "/api/admin/hrm/payroll/run",
                headers=seller_headers,
                json={"pay_month": pay_month_ok, "branch_id": hq_id},
            ).status_code
            == 403
        )

        # RBAC: accountant has HRM_READ (200) but lacks HRM_WRITE (403)
        assert client.get("/api/admin/hrm/payroll", headers=acct_headers).status_code == 200
        assert (
            client.post(
                "/api/admin/hrm/payroll/run",
                headers=acct_headers,
                json={"pay_month": pay_month_ok, "branch_id": hq_id},
            ).status_code
            == 403
        )

        # Validation: invalid pay_month -> 422
        assert (
            client.post(
                "/api/admin/hrm/payroll/run",
                headers=owner_headers,
                json={"pay_month": "2025-13", "branch_id": hq_id},
            ).status_code
            == 422
        )

        # Validation: non-existent branch -> 404
        assert (
            client.post(
                "/api/admin/hrm/payroll/run",
                headers=owner_headers,
                json={"pay_month": pay_month_ok, "branch_id": str(uuid4())},
            ).status_code
            == 404
        )

        # Validation: branch with no active salaried employees -> 422
        empty_resp = client.post(
            "/api/admin/branches",
            headers=owner_headers,
            json={
                "code": f"EP-{str(uuid4())[:4].upper()}",
                "name": "Empty Payroll Branch",
                "city": "Can Tho",
            },
        )
        assert empty_resp.status_code == 201, empty_resp.text
        empty_branch_id = empty_resp.json()["id"]
        empty_run = client.post(
            "/api/admin/hrm/payroll/run",
            headers=owner_headers,
            json={"pay_month": pay_month_ok, "branch_id": empty_branch_id},
        )
        assert empty_run.status_code == 422, empty_run.text

        # Calculate expected active HQ headcount & total salary (paginated for persistent DBs)
        hq_employees = _list_all_branch_employees(client, owner_headers, hq_id)
        active_hq = [e for e in hq_employees if e["status"] == "active"]
        expected_count = len(active_hq)
        expected_salary = sum(int(str(e["monthly_salary_cents"])) for e in active_hq)
        assert expected_count >= 1
        assert expected_salary > 0

        # 1. Run payroll for HQ branch on 2025-11 -> 201
        run_resp = client.post(
            "/api/admin/hrm/payroll/run",
            headers=owner_headers,
            json={"pay_month": pay_month_ok, "branch_id": hq_id},
        )
        assert run_resp.status_code == 201, run_resp.text
        run_data = run_resp.json()
        assert run_data["branch_id"] == hq_id
        assert run_data["branch_name"] == hq_branch["name"]
        assert run_data["pay_month"] == pay_month_ok
        assert run_data["employee_count"] == expected_count
        assert run_data["total_salary_cents"] == expected_salary
        assert run_data["status"] == "posted"
        assert run_data["run_by_email"] == "owner@kuro.dev"
        assert run_data["entry_number"].startswith("JE-")
        assert run_data["journal_entry_id"]
        assert run_data["created_at"]

        # Verify GET /api/admin/hrm/payroll lists the posted run
        listed = client.get(
            "/api/admin/hrm/payroll",
            headers=owner_headers,
            params={"branch_id": hq_id},
        )
        assert listed.status_code == 200, listed.text
        listed_items = listed.json()
        matched = [item for item in listed_items if item["id"] == run_data["id"]]
        assert len(matched) == 1
        assert matched[0]["entry_number"] == run_data["entry_number"]
        assert matched[0]["total_salary_cents"] == expected_salary
        assert matched[0]["employee_count"] == expected_count
        assert matched[0]["branch_name"] == hq_branch["name"]

        # Verify Accounting Financial Statements include 5300 expense and remain balanced
        stmt = client.get(
            "/api/admin/accounting/statements",
            headers=acct_headers,
            params={
                "branch_id": hq_id,
                "date_from": "2025-11-01",
                "date_to": "2025-11-30",
            },
        )
        assert stmt.status_code == 200, stmt.text
        stmt_body = stmt.json()
        assert stmt_body["balance_sheet"]["balanced"] is True
        exp_by_code = {a["code"]: a for a in stmt_body["profit_and_loss"]["expense_accounts"]}
        assert exp_by_code["5300"]["debit_cents"] >= expected_salary
        assert exp_by_code["5300"]["balance_cents"] >= expected_salary

        # Unfiltered statements also include 5300 expense and remain strictly balanced
        unfiltered_stmt = client.get("/api/admin/accounting/statements", headers=acct_headers)
        assert unfiltered_stmt.status_code == 200, unfiltered_stmt.text
        unfiltered_body = unfiltered_stmt.json()
        assert unfiltered_body["balance_sheet"]["balanced"] is True
        unfiltered_exp = {
            a["code"]: a for a in unfiltered_body["profit_and_loss"]["expense_accounts"]
        }
        assert unfiltered_exp["5300"]["balance_cents"] >= expected_salary

        # 2. Duplicate payroll run for 2025-11 + same HQ branch -> 409 Conflict
        dup_resp = client.post(
            "/api/admin/hrm/payroll/run",
            headers=owner_headers,
            json={"pay_month": pay_month_ok, "branch_id": hq_id},
        )
        assert dup_resp.status_code == 409, dup_resp.text

        # 3. Lock 2025-10 in accounting_period_locks -> payroll run for 2025-10 -> 422
        lock_resp = client.post(
            "/api/admin/accounting/period-locks",
            headers=acct_headers,
            json={"period_month": pay_month_locked},
        )
        assert lock_resp.status_code == 201, lock_resp.text

        locked_run = client.post(
            "/api/admin/hrm/payroll/run",
            headers=owner_headers,
            json={"pay_month": pay_month_locked, "branch_id": hq_id},
        )
        assert locked_run.status_code == 422, locked_run.text
        assert pay_month_locked in locked_run.text

        # Confirm no payroll_run was inserted for locked month
        after_locked = client.get(
            "/api/admin/hrm/payroll",
            headers=owner_headers,
            params={"branch_id": hq_id},
        ).json()
        assert all(item["pay_month"] != pay_month_locked for item in after_locked)

        # 4. Branch-scoped branch_manager on Branch B attempting HQ payroll -> 403
        invited = client.post(
            "/api/admin/team",
            headers=owner_headers,
            json={
                "email": bm_email,
                "full_name": "Branch B Payroll Manager",
                "password": bm_password,
                "role": "branch_manager",
                "branch_id": branch_b_id,
            },
        )
        assert invited.status_code == 201, invited.text
        bm_user_id = invited.json()["user_id"]

        bm_token = login_as(client, bm_email, bm_password)
        bm_headers = {"Authorization": f"Bearer {bm_token}", "X-Company-Slug": "kuro-group"}

        cross_run = client.post(
            "/api/admin/hrm/payroll/run",
            headers=bm_headers,
            json={"pay_month": "2025-12", "branch_id": hq_id},
        )
        assert cross_run.status_code == 403, cross_run.text

        cross_list = client.get(
            "/api/admin/hrm/payroll",
            headers=bm_headers,
            params={"branch_id": hq_id},
        )
        assert cross_list.status_code == 403, cross_list.text

        # Omitting branch_id auto-scopes GET to Branch B (no HQ runs leaked)
        own_list = client.get("/api/admin/hrm/payroll", headers=bm_headers)
        assert own_list.status_code == 200, own_list.text
        assert all(item["branch_id"] == branch_b_id for item in own_list.json())
    finally:
        client.delete(
            f"/api/admin/accounting/period-locks/{pay_month_locked}",
            headers=acct_headers,
        )
        _cleanup_payroll_for_months([pay_month_ok, pay_month_locked, "2025-12"])
        if bm_user_id:
            client.delete(f"/api/admin/team/{bm_user_id}", headers=owner_headers)
        _cleanup_user_by_email(bm_email)
        ctx = SqlAlchemyCompanyRepository().get_active_company_by_slug("kuro-group")
        with company_session(ctx) as conn:
            for bid in (empty_branch_id, temp_branch_b_id):
                if bid:
                    conn.execute(
                        text("DELETE FROM branches WHERE id = :id"),
                        {"id": UUID(bid)},
                    )


def test_hrm_payroll_defaults_to_hq_and_excludes_non_active_employees(client: TestClient) -> None:
    owner_token = login_as(client, "owner@kuro.dev")
    owner_headers = {"Authorization": f"Bearer {owner_token}", "X-Company-Slug": "kuro-group"}
    acct_token = login_as(client, "accountant@kuro.dev")
    acct_headers = {"Authorization": f"Bearer {acct_token}", "X-Company-Slug": "kuro-group"}

    pay_month = "2025-09"
    _cleanup_payroll_for_months([pay_month])

    branches = client.get("/api/admin/branches", headers=owner_headers).json()
    hq_id = next(b["id"] for b in branches if b["is_headquarters"])

    inactive_emp_id: str | None = None
    try:
        # Baseline active HQ employees (paginated for persistent DBs)
        hq_before = [
            e
            for e in _list_all_branch_employees(client, owner_headers, hq_id)
            if e["status"] == "active"
        ]
        expected_count = len(hq_before)
        expected_salary = sum(int(str(e["monthly_salary_cents"])) for e in hq_before)

        # Add an employee on HQ and mark them on_leave so they must NOT be included in payroll
        created = client.post(
            "/api/admin/hrm/employees",
            headers=owner_headers,
            json={
                "branch_id": hq_id,
                "employee_code": f"LV-{uuid4().hex[:6].upper()}",
                "full_name": "On Leave Staff",
                "email": f"leave-{uuid4().hex[:6]}@kuro.dev",
                "department": "Operations",
                "job_title": "Specialist",
                "monthly_salary_cents": 999999,
            },
        )
        assert created.status_code == 201, created.text
        inactive_emp_id = created.json()["id"]
        patched = client.patch(
            f"/api/admin/hrm/employees/{inactive_emp_id}",
            headers=owner_headers,
            json={"status": "on_leave"},
        )
        assert patched.status_code == 200, patched.text

        # Omit branch_id -> defaults to HQ branch
        run_resp = client.post(
            "/api/admin/hrm/payroll/run",
            headers=owner_headers,
            json={"pay_month": pay_month},
        )
        assert run_resp.status_code == 201, run_resp.text
        run_data = run_resp.json()
        assert run_data["branch_id"] == hq_id
        assert run_data["employee_count"] == expected_count
        assert run_data["total_salary_cents"] == expected_salary

        # Verify journal entry posted on 2025-09-28 with DR 5300 / CR 1120
        stmt = client.get(
            "/api/admin/accounting/statements",
            headers=acct_headers,
            params={
                "branch_id": hq_id,
                "date_from": "2025-09-28",
                "date_to": "2025-09-28",
            },
        )
        assert stmt.status_code == 200, stmt.text
        body = stmt.json()
        assert body["balance_sheet"]["balanced"] is True
        exp_5300 = next(
            a for a in body["profit_and_loss"]["expense_accounts"] if a["code"] == "5300"
        )
        bank_1120 = next(a for a in body["balance_sheet"]["asset_accounts"] if a["code"] == "1120")
        assert exp_5300["debit_cents"] == expected_salary
        assert bank_1120["credit_cents"] == expected_salary
    finally:
        _cleanup_payroll_for_months([pay_month])
        if inactive_emp_id:
            client.delete(f"/api/admin/hrm/employees/{inactive_emp_id}", headers=owner_headers)
