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
                "code": f"TH-{str(uuid4())[:4].upper()}",
                "name": "Temp HRM Branch B",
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


def test_hrm_crud_and_branch_scope_enforcement(client: TestClient) -> None:
    owner_token = login_as(client, "owner@kuro.dev")
    owner_headers = {"Authorization": f"Bearer {owner_token}", "X-Company-Slug": "kuro-group"}

    branch_a, branch_b, temp_branch_id = _ensure_two_active_branches(client, owner_headers)
    branch_a_id = branch_a["id"]
    branch_b_id = branch_b["id"]

    bm_email = f"scoped-bm-{uuid4().hex[:8]}@kuro.dev"
    bm_password = "TempManager123!"
    bm_user_id: str | None = None
    created_employee_ids: list[str] = []

    try:
        invited = client.post(
            "/api/admin/team",
            headers=owner_headers,
            json={
                "email": bm_email,
                "full_name": "Branch A Manager",
                "password": bm_password,
                "role": "branch_manager",
                "branch_id": branch_a_id,
            },
        )
        assert invited.status_code == 201, invited.text
        bm_user_id = invited.json()["user_id"]

        bm_token = login_as(client, bm_email, bm_password)
        bm_headers = {"Authorization": f"Bearer {bm_token}", "X-Company-Slug": "kuro-group"}

        # Owner creates temp employee in Branch B
        emp_b_resp = client.post(
            "/api/admin/hrm/employees",
            headers=owner_headers,
            json={
                "branch_id": branch_b_id,
                "employee_code": f"EB-{uuid4().hex[:6].upper()}",
                "full_name": "Linh Nguyen",
                "email": f"linh-{uuid4().hex[:6]}@kuro.dev",
                "department": "Logistics",
                "job_title": "Warehouse Lead",
                "monthly_salary_cents": 220000,
            },
        )
        assert emp_b_resp.status_code == 201, emp_b_resp.text
        emp_b_id = emp_b_resp.json()["id"]
        created_employee_ids.append(emp_b_id)

        # Branch-A-scoped branch_manager cannot list Branch B, create in Branch B,
        # or PATCH/DELETE Branch B employee
        assert (
            client.get(
                "/api/admin/hrm/employees",
                headers=bm_headers,
                params={"branch_id": branch_b_id},
            ).status_code
            == 403
        )
        bm_list = client.get("/api/admin/hrm/employees", headers=bm_headers)
        assert bm_list.status_code == 200, bm_list.text
        assert all(e["branch_id"] == branch_a_id for e in bm_list.json())
        assert all(e["id"] != emp_b_id for e in bm_list.json())

        assert (
            client.post(
                "/api/admin/hrm/employees",
                headers=bm_headers,
                json={
                    "branch_id": branch_b_id,
                    "employee_code": f"X-{uuid4().hex[:6].upper()}",
                    "full_name": "Blocked Hire",
                    "email": "blocked@kuro.dev",
                    "department": "Ops",
                    "job_title": "Staff",
                    "monthly_salary_cents": 150000,
                },
            ).status_code
            == 403
        )
        assert (
            client.patch(
                f"/api/admin/hrm/employees/{emp_b_id}",
                headers=bm_headers,
                json={"monthly_salary_cents": 250000},
            ).status_code
            == 403
        )
        assert (
            client.delete(
                f"/api/admin/hrm/employees/{emp_b_id}",
                headers=bm_headers,
            ).status_code
            == 403
        )

        # Branch-A-scoped branch_manager CAN create in own scope (defaulting to Branch A)
        emp_a_resp = client.post(
            "/api/admin/hrm/employees",
            headers=bm_headers,
            json={
                "employee_code": f"EA-{uuid4().hex[:6].upper()}",
                "full_name": "Minh Pham",
                "email": f"minh-{uuid4().hex[:6]}@kuro.dev",
                "department": "Retail",
                "job_title": "Cashier",
                "monthly_salary_cents": 140000,
            },
        )
        assert emp_a_resp.status_code == 201, emp_a_resp.text
        emp_a_id = emp_a_resp.json()["id"]
        assert emp_a_resp.json()["branch_id"] == branch_a_id
        created_employee_ids.append(emp_a_id)

        # Scoped manager cannot move Branch A employee into Branch B
        assert (
            client.patch(
                f"/api/admin/hrm/employees/{emp_a_id}",
                headers=bm_headers,
                json={"branch_id": branch_b_id},
            ).status_code
            == 403
        )

        # Scoped manager CAN update and delete Branch A employee
        emp_a_patch = client.patch(
            f"/api/admin/hrm/employees/{emp_a_id}",
            headers=bm_headers,
            json={"job_title": "Senior Cashier", "monthly_salary_cents": 160000},
        )
        assert emp_a_patch.status_code == 200, emp_a_patch.text
        assert emp_a_patch.json()["job_title"] == "Senior Cashier"
        assert emp_a_patch.json()["monthly_salary_cents"] == 160000

        emp_a_del = client.delete(f"/api/admin/hrm/employees/{emp_a_id}", headers=bm_headers)
        assert emp_a_del.status_code == 204, emp_a_del.text
        created_employee_ids.remove(emp_a_id)

        # Owner can PATCH salary/department/status on Branch B employee (200) and DELETE (204)
        emp_b_patch = client.patch(
            f"/api/admin/hrm/employees/{emp_b_id}",
            headers=owner_headers,
            json={
                "department": "Supply Chain",
                "monthly_salary_cents": 275000,
                "status": "on_leave",
            },
        )
        assert emp_b_patch.status_code == 200, emp_b_patch.text
        patched_emp = emp_b_patch.json()
        assert patched_emp["id"] == emp_b_id
        assert patched_emp["department"] == "Supply Chain"
        assert patched_emp["monthly_salary_cents"] == 275000
        assert patched_emp["status"] == "on_leave"
        assert patched_emp["branch_id"] == branch_b_id

        # Missing employee -> 404
        assert (
            client.patch(
                f"/api/admin/hrm/employees/{uuid4()}",
                headers=owner_headers,
                json={"department": "Ghost"},
            ).status_code
            == 404
        )

        emp_b_del = client.delete(f"/api/admin/hrm/employees/{emp_b_id}", headers=owner_headers)
        assert emp_b_del.status_code == 204, emp_b_del.text
        created_employee_ids.remove(emp_b_id)

        assert (
            client.delete(f"/api/admin/hrm/employees/{emp_b_id}", headers=owner_headers).status_code
            == 404
        )
    finally:
        ctx = SqlAlchemyCompanyRepository().get_active_company_by_slug("kuro-group")
        with company_session(ctx) as conn:
            for eid in created_employee_ids:
                conn.execute(text("DELETE FROM employees WHERE id = :id"), {"id": UUID(eid)})
        if bm_user_id:
            client.delete(f"/api/admin/team/{bm_user_id}", headers=owner_headers)
        _cleanup_user_by_email(bm_email)
        if temp_branch_id:
            with company_session(ctx) as conn:
                conn.execute(
                    text("DELETE FROM branches WHERE id = :id"),
                    {"id": UUID(temp_branch_id)},
                )


def test_blog_crud_and_public_visibility(client: TestClient) -> None:
    owner_token = login_as(client, "owner@kuro.dev")
    owner_headers = {"Authorization": f"Bearer {owner_token}", "X-Company-Slug": "kuro-group"}
    seller_token = login_as(client, "seller@kuro.dev")
    seller_headers = {"Authorization": f"Bearer {seller_token}", "X-Company-Slug": "kuro-group"}

    post_slug = f"crud-post-{uuid4().hex[:8]}"
    post_id: str | None = None

    try:
        created = client.post(
            "/api/admin/blog",
            headers=owner_headers,
            json={
                "slug": post_slug,
                "title": "Initial Launch Notes",
                "excerpt": "First draft excerpt",
                "content_md": "# Hello\nInitial body.",
                "seo_title": "Launch SEO",
                "seo_description": "Launch desc",
                "author_name": "Kuro Editor",
                "is_published": True,
            },
        )
        assert created.status_code == 201, created.text
        post_id = created.json()["id"]

        # Visible in public blog initially
        pub_before = client.get("/api/public/blog", headers={"X-Company-Slug": "kuro-group"})
        assert pub_before.status_code == 200
        assert any(p["id"] == post_id and p["slug"] == post_slug for p in pub_before.json())

        # Seller lacks blog:write -> 403 on PATCH and DELETE
        assert (
            client.patch(
                f"/api/admin/blog/{post_id}",
                headers=seller_headers,
                json={"title": "Unauthorized Edit"},
            ).status_code
            == 403
        )
        assert (
            client.delete(f"/api/admin/blog/{post_id}", headers=seller_headers).status_code == 403
        )

        # Owner PATCH title + is_published=False -> 200
        patched = client.patch(
            f"/api/admin/blog/{post_id}",
            headers=owner_headers,
            json={
                "title": "Updated Unpublished Title",
                "excerpt": "Updated excerpt",
                "content_md": "# Updated\nRevised body.",
                "seo_title": "Updated SEO Title",
                "seo_description": "Updated SEO Desc",
                "is_published": False,
            },
        )
        assert patched.status_code == 200, patched.text
        body = patched.json()
        assert body["id"] == post_id
        assert body["title"] == "Updated Unpublished Title"
        assert body["excerpt"] == "Updated excerpt"
        assert body["seo_title"] == "Updated SEO Title"
        assert body["seo_description"] == "Updated SEO Desc"
        assert body["is_published"] is False

        # Confirmed hidden from /api/public/blog but visible in /api/admin/blog
        pub_after = client.get("/api/public/blog", headers={"X-Company-Slug": "kuro-group"})
        assert pub_after.status_code == 200
        assert all(p["id"] != post_id for p in pub_after.json())

        admin_list = client.get("/api/admin/blog", headers=owner_headers)
        assert admin_list.status_code == 200
        matched = [p for p in admin_list.json() if p["id"] == post_id]
        assert len(matched) == 1
        assert matched[0]["title"] == "Updated Unpublished Title"
        assert matched[0]["is_published"] is False

        # Missing post -> 404
        assert (
            client.patch(
                f"/api/admin/blog/{uuid4()}",
                headers=owner_headers,
                json={"title": "Missing Post"},
            ).status_code
            == 404
        )

        # DELETE -> 204
        deleted = client.delete(f"/api/admin/blog/{post_id}", headers=owner_headers)
        assert deleted.status_code == 204, deleted.text
        deleted_id = post_id
        post_id = None

        assert (
            client.delete(f"/api/admin/blog/{deleted_id}", headers=owner_headers).status_code == 404
        )
        admin_after_del = client.get("/api/admin/blog", headers=owner_headers).json()
        assert all(p["id"] != deleted_id for p in admin_after_del)
    finally:
        if post_id:
            ctx = SqlAlchemyCompanyRepository().get_active_company_by_slug("kuro-group")
            with company_session(ctx) as conn:
                conn.execute(text("DELETE FROM blog_posts WHERE id = :id"), {"id": UUID(post_id)})


def test_lookup_admin_list_details_contract_and_crud(client: TestClient) -> None:
    owner_token = login_as(client, "owner@kuro.dev")
    owner_headers = {"Authorization": f"Bearer {owner_token}", "X-Company-Slug": "kuro-group"}
    seller_token = login_as(client, "seller@kuro.dev")
    seller_headers = {"Authorization": f"Bearer {seller_token}", "X-Company-Slug": "kuro-group"}

    rec_code = f"LKP-{uuid4().hex[:8].upper()}"
    record_id: str | None = None

    try:
        created = client.post(
            "/api/admin/lookup/records",
            headers=owner_headers,
            json={
                "record_code": rec_code,
                "category": "certificate",
                "subject_name": "Batch Quality Certificate",
                "status_badge": "verified",
                "summary": "Initial QC batch summary",
                "details": {"batch": "B-99", "origin": "Da Nang"},
                "query_fee_cents": 350,
            },
        )
        assert created.status_code == 201, created.text
        record_id = created.json()["id"]

        # Seller lacks lookup:manage -> 403 on admin list / patch / delete
        assert client.get("/api/admin/lookup/records", headers=seller_headers).status_code == 403
        assert (
            client.patch(
                f"/api/admin/lookup/records/{record_id}",
                headers=seller_headers,
                json={"query_fee_cents": 500},
            ).status_code
            == 403
        )
        assert (
            client.delete(
                f"/api/admin/lookup/records/{record_id}",
                headers=seller_headers,
            ).status_code
            == 403
        )

        # Verify appears in GET /api/admin/lookup/records with details_json -> details
        admin_records = client.get("/api/admin/lookup/records", headers=owner_headers)
        assert admin_records.status_code == 200, admin_records.text
        matches = [r for r in admin_records.json() if r["id"] == record_id]
        assert len(matches) == 1
        rec = matches[0]
        assert rec["record_code"] == rec_code
        assert rec["details"]["batch"] == "B-99"
        assert rec["details"]["origin"] == "Da Nang"
        assert "details_json" not in rec
        assert rec["query_fee_cents"] == 350
        assert "created_at" in rec

        # PATCH query_fee_cents and details -> 200
        patched = client.patch(
            f"/api/admin/lookup/records/{record_id}",
            headers=owner_headers,
            json={
                "category": "audit_cert",
                "subject_name": "Updated QC Certificate",
                "status_badge": "audited",
                "summary": "Revised summary",
                "details": {"batch": "B-100", "inspector": "QA-1"},
                "query_fee_cents": 500,
            },
        )
        assert patched.status_code == 200, patched.text
        p_body = patched.json()
        assert p_body["id"] == record_id
        assert p_body["category"] == "audit_cert"
        assert p_body["subject_name"] == "Updated QC Certificate"
        assert p_body["status_badge"] == "audited"
        assert p_body["summary"] == "Revised summary"
        assert p_body["query_fee_cents"] == 500
        assert p_body["details"] == {"batch": "B-100", "inspector": "QA-1"}
        assert "details_json" not in p_body

        # Re-read from list endpoint to confirm persistence
        reloaded = [
            r
            for r in client.get("/api/admin/lookup/records", headers=owner_headers).json()
            if r["id"] == record_id
        ]
        assert len(reloaded) == 1
        assert reloaded[0]["query_fee_cents"] == 500
        assert reloaded[0]["details"] == {"batch": "B-100", "inspector": "QA-1"}

        # Missing record -> 404
        assert (
            client.patch(
                f"/api/admin/lookup/records/{uuid4()}",
                headers=owner_headers,
                json={"query_fee_cents": 100},
            ).status_code
            == 404
        )

        # DELETE -> 204
        deleted = client.delete(f"/api/admin/lookup/records/{record_id}", headers=owner_headers)
        assert deleted.status_code == 204, deleted.text
        deleted_id = record_id
        record_id = None

        assert (
            client.delete(
                f"/api/admin/lookup/records/{deleted_id}", headers=owner_headers
            ).status_code
            == 404
        )
        remaining = client.get("/api/admin/lookup/records", headers=owner_headers).json()
        assert all(r["id"] != deleted_id for r in remaining)
    finally:
        if record_id:
            ctx = SqlAlchemyCompanyRepository().get_active_company_by_slug("kuro-group")
            with company_session(ctx) as conn:
                conn.execute(
                    text("DELETE FROM lookup_records WHERE id = :id"),
                    {"id": UUID(record_id)},
                )
