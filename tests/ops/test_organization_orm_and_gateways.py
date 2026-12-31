from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from scripts.check_architecture import Violation, classify_file, scan_file
from sqlalchemy import select, text

from app.modules.accounting import public as accounting_public
from app.modules.blog import public as blog_public
from app.modules.commerce import public as commerce_public
from app.modules.hrm import public as hrm_public
from app.modules.lookup import public as lookup_public
from app.organization.audit import public as audit_public
from app.organization.branches import public as branches_public
from app.organization.customer_portal import public as customer_portal_public
from app.organization.customer_portal.infrastructure.models import CustomerOtpCodeModel
from app.organization.customer_portal.infrastructure.repository import (
    SqlAlchemyCustomerPortalRepository,
)
from app.organization.identity import public as identity_public
from app.organization.isolation import public as isolation_public
from app.organization.isolation.infrastructure.repository import SqlAlchemyIsolationRepository
from app.organization.kanban import public as kanban_public
from app.organization.kanban.infrastructure.models import (
    KanbanTaskCommentModel,
    KanbanTaskModel,
)
from app.organization.kanban.infrastructure.repository import SqlAlchemyTenantKanbanRepository
from app.organization.maintenance import public as maintenance_public
from app.organization.maintenance.infrastructure.models import MaintenanceAccessRequestModel
from app.organization.maintenance.infrastructure.repository import SqlAlchemyMaintenanceRepository
from app.organization.messaging import public as messaging_public
from app.organization.messaging.infrastructure.models import TenantMessageModel
from app.organization.messaging.infrastructure.repository import SqlAlchemyTenantMessagingRepository
from app.organization.workspace import public as workspace_public
from app.organization.workspace.infrastructure.models import WorkspaceUiConfigModel
from app.platform.companies import public as companies_public
from app.shared_kernel.domain.constants import Role
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext, MembershipClaim
from app.shared_kernel.infrastructure.db.company_ddl import drop_company_schema
from app.shared_kernel.infrastructure.db.orm import orm_session
from app.shared_kernel.infrastructure.db.session import (
    admin_transaction,
    company_session,
    control_session,
    owner_transaction,
)


def _write(root: Path, rel_path: str, content: str) -> Path:
    file_path = root / rel_path
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_text(content, encoding="utf-8")
    return file_path


def _rules(violations: list[Violation]) -> set[str]:
    return {v.rule for v in violations}


def _kuro_ctx() -> CompanyContext:
    ctx = companies_public.get_company_by_slug("kuro-group")
    assert ctx is not None
    return ctx


@contextmanager
def _ephemeral_starter_company() -> Iterator[CompanyContext]:
    slug = f"w3st-{uuid4().hex[:8]}"
    owner_email = f"owner-{slug}@example.test"
    ctx = companies_public.create_company_with_schema(
        slug=slug,
        name=f"Wave3 Starter {slug}",
        industry="services",
        owner_email=owner_email,
        plan_code="starter",
    )
    branches_public.ensure_default_branch(ctx)
    workspace_public.ensure_default_workspace_config(
        ctx,
        brand_name=ctx.name,
        tagline="Wave 3 starter tenant",
    )
    try:
        yield ctx
    finally:
        with owner_transaction() as conn:
            drop_company_schema(conn, ctx.schema_name)
        with admin_transaction() as conn:
            conn.execute(
                text("DELETE FROM public.schema_migration_history WHERE target_schema = :schema"),
                {"schema": ctx.schema_name},
            )
            conn.execute(
                text("DELETE FROM public.companies WHERE id = :cid"),
                {"cid": ctx.company_id},
            )


def test_kanban_atomic_rollback_reverts_task_comment_and_audit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Raising inside a kanban transaction rolls back task, comment, and audit.public write."""
    ctx = _kuro_ctx()
    task_id = uuid4()
    comment_id = uuid4()
    task_number = f"TSK-RB-{uuid4().hex[:6].upper()}"
    audit_marker = f"kanban.rollback_probe.{uuid4().hex[:8]}"

    with pytest.raises(RuntimeError, match="forced-atomic-rollback"), company_session(ctx) as conn:
        db = orm_session(conn)
        db.add(
            KanbanTaskModel(
                id=task_id,
                company_id=ctx.company_id,
                branch_id=None,
                task_number=task_number,
                title="Atomic Rollback Probe",
                description="Should never commit",
                status="todo",
                priority="medium",
                assignee_user_id=None,
                assignee_name="",
                assignee_email="",
                due_date=None,
                tags_json=["rollback"],
                position=999,
                version_lock=1,
                created_by_email="owner@kuro.dev",
            )
        )
        db.flush()
        db.add(
            KanbanTaskCommentModel(
                id=comment_id,
                company_id=ctx.company_id,
                task_id=task_id,
                author_user_id=None,
                author_email="owner@kuro.dev",
                author_name="Kuro Owner",
                body="Comment rolled back with task",
            )
        )
        db.flush()
        audit_public.record_audit_event(
            ctx,
            actor_email="owner@kuro.dev",
            actor_role=Role.COMPANY_OWNER.value,
            action=audit_marker,
            resource_type="kanban_task",
            resource_id=str(task_id),
            metadata={"task_number": task_number},
            conn=conn,
        )
        raise RuntimeError("forced-atomic-rollback")

    with company_session(ctx) as conn:
        db = orm_session(conn)
        assert db.scalar(select(KanbanTaskModel).where(KanbanTaskModel.id == task_id)) is None
        assert (
            db.scalar(select(KanbanTaskCommentModel).where(KanbanTaskCommentModel.id == comment_id))
            is None
        )
        audit_hits = audit_public.list_recent_audit_logs(
            ctx,
            action=audit_marker,
            limit=10,
            conn=conn,
        )
        assert audit_hits == []

    # Real repository path: if record_audit_event fails inside create_task, the task rolls back!
    repo = SqlAlchemyTenantKanbanRepository()
    rollback_title = f"CreateTask Rollback Probe {uuid4().hex[:8]}"

    def _fail_audit(*_args: object, **_kwargs: object) -> dict[str, object]:
        raise RuntimeError("audit-gateway-boom")

    monkeypatch.setattr(
        "app.organization.kanban.infrastructure.repository.record_audit_event",
        _fail_audit,
    )
    with pytest.raises(RuntimeError, match="audit-gateway-boom"):
        repo.create_task(
            ctx,
            actor_email="owner@kuro.dev",
            actor_role=Role.COMPANY_OWNER.value,
            title=rollback_title,
            description="Must not persist when audit fails",
            status="todo",
            priority="medium",
            assignee_user_id=None,
            assignee_name="",
            assignee_email="",
            branch_id=None,
            due_date=None,
            tags=["atomic"],
        )

    with company_session(ctx) as conn:
        persisted = orm_session(conn).scalar(
            select(KanbanTaskModel).where(KanbanTaskModel.title == rollback_title)
        )
        assert persisted is None

    # Also verify repository + public gateway count and board batch enrichment
    board = repo.get_board(ctx)
    assert board["total"] == kanban_public.count_kanban_tasks(ctx)
    assert isinstance(board["branches"], list)
    assert isinstance(board["assignees"], list)


def test_maintenance_readonly_trace_and_temp_tech_lifecycle_via_public_gateways() -> None:
    """Maintenance uses pg_introspection + identity.public + audit.public with 0 raw text()."""
    ctx = _kuro_ctx()
    repo = SqlAlchemyMaintenanceRepository()
    suffix = uuid4().hex[:8]
    tech_email = f"w3-maint-{suffix}@kuro.dev"
    tech_user_id: UUID | None = None
    request_id: UUID | None = None

    try:
        tech = repo.create_technician(
            ctx,
            email=tech_email,
            full_name="Wave 3 Maint Tech",
            password="MaintPassword123!",
            ttl_days=3,
            notes="Wave 3 gateway test",
        )
        tech_user_id = UUID(tech["user_id"])
        assert tech["status"] == "active"

        # Listed via identity.public
        listed = repo.list_technicians(ctx)
        assert any(t["user_id"] == str(tech_user_id) for t in listed)

        tech_principal = AuthPrincipal(
            user_id=tech_user_id,
            email=tech_email,
            full_name="Wave 3 Maint Tech",
            is_platform_admin=False,
            memberships={
                ctx.slug: MembershipClaim(
                    role=Role.MAINTENANCE_TECH,
                    branch_id=None,
                    is_temp_maintenance=True,
                    expires_at=tech["expires_at"],
                )
            },
        )
        pending_before = maintenance_public.count_pending_requests(ctx)
        req = repo.create_access_request(
            ctx,
            principal=tech_principal,
            module_code="commerce",
            reason="Wave 3 read-only trace check",
            requested_duration_hours=12,
        )
        request_id = UUID(req["id"])
        assert maintenance_public.count_pending_requests(ctx) == pending_before + 1
        assert maintenance_public.has_active_module_grant(ctx, tech_user_id, "commerce") is False

        approved = repo.review_access_request(
            ctx,
            request_id,
            approve=True,
            reviewer_email="owner@kuro.dev",
            duration_hours=6,
            review_note="Approved in Wave 3 test",
        )
        assert approved["status"] == "approved"
        assert maintenance_public.has_active_module_grant(ctx, tech_user_id, "commerce") is True

        # Read-only trace data via pg_introspection.sample_table_rows_readonly
        trace_data = repo.read_module_trace_data(ctx, "commerce", limit=5)
        assert trace_data["read_only_transaction"] is True
        assert trace_data["module_code"] == "commerce"
        table_names = {t["table_name"] for t in trace_data["tables"]}
        assert "products" in table_names

        # Read-only trace logs via audit.public
        trace_logs = repo.read_module_trace_logs(ctx, "commerce", limit=10)
        assert trace_logs["read_only_transaction"] is True
        assert isinstance(trace_logs["audit_logs"], list)
        assert isinstance(trace_logs["outbox_events"], list)

        # Revoke technician -> clamps/revokes grants via ORM + identity.public
        revoked = repo.revoke_technician(ctx, tech_user_id)
        assert revoked["status"] == "revoked"
        assert maintenance_public.has_active_module_grant(ctx, tech_user_id, "commerce") is False
    finally:
        if request_id is not None:
            with company_session(ctx) as conn:
                conn.execute(
                    text("DELETE FROM maintenance_access_requests WHERE id = :rid"),
                    {"rid": request_id},
                )
        if tech_user_id is not None:
            with company_session(ctx) as conn:
                conn.execute(
                    text("DELETE FROM maintenance_access_requests WHERE technician_user_id = :uid"),
                    {"uid": tech_user_id},
                )
            with control_session() as conn:
                conn.execute(
                    text("DELETE FROM public.company_memberships WHERE user_id = :uid"),
                    {"uid": tech_user_id},
                )
                conn.execute(
                    text("DELETE FROM public.users WHERE id = :uid"),
                    {"uid": tech_user_id},
                )


def test_customer_portal_otp_orm_parity_and_cross_module_gateways() -> None:
    """CustomerPortal OTP uses CustomerOtpCodeModel ORM and commerce/lookup/branches gateways."""
    ctx = _kuro_ctx()
    repo = SqlAlchemyCustomerPortalRepository()
    email = f"w3-cust-{uuid4().hex[:8]}@example.test"
    code_hash = "a" * 64
    wrong_hash = "b" * 64

    try:
        active_before = customer_portal_public.count_active_otp_challenges(ctx)
        repo.store_otp_challenge(ctx, email, code_hash)
        assert customer_portal_public.count_active_otp_challenges(ctx) >= active_before + 1

        # Verify ORM row exists in public.customer_otp_codes
        with control_session() as conn:
            otp = orm_session(conn).scalar(
                select(CustomerOtpCodeModel)
                .where(
                    CustomerOtpCodeModel.company_id == ctx.company_id,
                    CustomerOtpCodeModel.email == email,
                )
                .order_by(CustomerOtpCodeModel.created_at.desc())
                .limit(1)
            )
            assert otp is not None
            assert otp.code_hash == code_hash
            assert otp.consumed_at is None
            assert otp.failed_attempts == 0

        # Wrong hash increments failed_attempts without consuming
        assert repo.consume_otp_challenge(ctx, email, wrong_hash, max_failed_attempts=5) is False
        with control_session() as conn:
            otp_after_fail = orm_session(conn).scalar(
                select(CustomerOtpCodeModel)
                .where(
                    CustomerOtpCodeModel.company_id == ctx.company_id,
                    CustomerOtpCodeModel.email == email,
                )
                .order_by(CustomerOtpCodeModel.created_at.desc())
                .limit(1)
            )
            assert otp_after_fail is not None
            assert otp_after_fail.failed_attempts == 1
            assert otp_after_fail.consumed_at is None

        # Correct hash consumes once; replay fails
        assert repo.consume_otp_challenge(ctx, email, code_hash, max_failed_attempts=5) is True
        assert repo.consume_otp_challenge(ctx, email, code_hash, max_failed_attempts=5) is False

        # Cross-module commerce.public + lookup.public return clean lists for unknown customer
        assert (
            commerce_public.list_customer_orders_with_items_and_refunds(ctx, customer_email=email)
            == []
        )
        assert lookup_public.list_customer_lookup_orders(ctx, requester_email=email) == []
        orders, total_orders = repo.list_orders_paginated(ctx, email)
        assert orders == [] and total_orders == 0
        lookups, total_lookups = repo.list_lookups_paginated(ctx, email)
        assert lookups == [] and total_lookups == 0
    finally:
        with control_session() as conn:
            conn.execute(
                text(
                    "DELETE FROM public.customer_otp_codes "
                    "WHERE company_id = :cid AND lower(email) = lower(:email)"
                ),
                {"cid": ctx.company_id, "email": email},
            )


def test_isolation_proof_and_optional_module_dashboard_counts() -> None:
    """Isolation preserves 27-table FORCE RLS proof and cleanly counts optional modules."""
    kuro = _kuro_ctx()
    proof = isolation_public.run_isolation_proof(kuro)
    assert proof["layer_1_schema"]["passed"] is True
    assert proof["layer_2_db_role"]["passed"] is True
    assert proof["layer_3_force_rls"]["all_tables_forced"] is True
    assert proof["layer_3_force_rls"]["passed"] is True
    assert len(proof["layer_3_force_rls"]["tables"]) >= 27

    # Starter tenant without commerce/hrm/accounting/lookup optional modules must NOT crash!
    with _ephemeral_starter_company() as starter_ctx:
        stats = SqlAlchemyIsolationRepository().get_dashboard_stats(starter_ctx)
        assert stats["branch_count"] >= 1
        assert stats["category_count"] == 0
        assert stats["product_count"] == 0
        assert stats["order_count"] == 0
        assert stats["paid_order_count"] == 0
        assert stats["revenue_cents"] == 0
        assert stats["employee_count"] == 0
        assert stats["journal_count"] == 0
        assert stats["lookup_record_count"] == 0
        assert stats["blog_count"] >= 0

        # Direct module gateway summary counters also guard with table_exists
        assert commerce_public.count_commerce_summary(starter_ctx) == {
            "categories": 0,
            "products": 0,
            "orders": 0,
            "paid_orders": 0,
            "revenue_cents": 0,
        }
        assert hrm_public.count_employees(starter_ctx) == 0
        assert accounting_public.count_journal_entries(starter_ctx) == 0
        assert lookup_public.count_lookup_records(starter_ctx) == 0
        assert blog_public.count_blog_posts(starter_ctx) >= 0

        # Workspace & messaging public gateways also work cleanly on starter tenant
        ws_cfg = workspace_public.get_workspace_config(starter_ctx)
        assert ws_cfg["slug"] == starter_ctx.slug
        assert messaging_public.count_tenant_messages(starter_ctx) == 0

        # Starter tenant FORCE RLS proof passes on core + default modules
        starter_proof = isolation_public.run_isolation_proof(starter_ctx)
        assert starter_proof["layer_3_force_rls"]["all_tables_forced"] is True
        assert starter_proof["layer_3_force_rls"]["passed"] is True


def test_wave3_models_and_messaging_orm_sanity() -> None:
    """Smoke-check ORM models and messaging/workspace/identity/branches Wave 3 gateways."""
    ctx = _kuro_ctx()
    ws_cfg = workspace_public.get_workspace_config(ctx)
    assert ws_cfg["slug"] == "kuro-group"
    with company_session(ctx) as conn:
        ws_row = orm_session(conn).scalar(
            select(WorkspaceUiConfigModel).where(
                WorkspaceUiConfigModel.company_id == ctx.company_id
            )
        )
        assert ws_row is not None
        assert ws_row.brand_name == ws_cfg["brand_name"]

    assert messaging_public.count_tenant_messages(ctx) >= 0
    assert len(branches_public.list_branches(ctx)) >= 1
    assert len(identity_public.list_active_company_members(ctx.company_id)) >= 1
    assert len(commerce_public.list_public_sitemap_products(ctx)) >= 1
    assert len(blog_public.list_public_sitemap_posts(ctx)) >= 1
    assert len(commerce_public.list_public_featured_products(ctx, limit=2)) <= 2
    assert len(blog_public.list_published_blog_posts_brief(ctx, limit=2)) <= 2
    assert len(lookup_public.list_public_lookup_records_brief(ctx, limit=2)) <= 2

    # Ensure model classes exist and map to expected tables
    assert MaintenanceAccessRequestModel.__tablename__ == "maintenance_access_requests"
    assert TenantMessageModel.__tablename__ == "tenant_messages"

    # Quick messaging ORM roundtrip with cleanup
    owner = identity_public.get_user_by_email("owner@kuro.dev")
    assert owner is not None
    owner_principal = AuthPrincipal(
        user_id=UUID(owner["id"]),
        email=str(owner["email"]),
        full_name=str(owner["full_name"]),
        is_platform_admin=False,
        memberships={ctx.slug: MembershipClaim(role=Role.COMPANY_OWNER, branch_id=None)},
    )
    msg_repo = SqlAlchemyTenantMessagingRepository()
    room_key = f"w3-room-{uuid4().hex[:8]}"
    created_id: UUID | None = None
    try:
        created = msg_repo.create_message(
            ctx,
            principal=owner_principal,
            room_key=room_key,
            recipient_user_id=None,
            body="Wave 3 ORM message check",
        )
        created_id = UUID(created["id"])
        msgs, total = msg_repo.list_messages(ctx, room_key=room_key)
        assert total == 1
        assert msgs[0]["id"] == str(created_id)
    finally:
        if created_id is not None:
            with company_session(ctx) as conn:
                conn.execute(
                    text("DELETE FROM tenant_messages WHERE id = :mid"),
                    {"mid": created_id},
                )


def test_arch_rules_for_organization_contexts_wave3(tmp_path: Path) -> None:
    """ARCH901/ARCH904/ARCH905 enforce strict isolation on all app/organization/** contexts."""
    # 1. Raw text() in any non-allowlisted organization repository triggers ARCH904
    for mod in ("workspace", "kanban", "messaging", "maintenance", "customer_portal"):
        rel = f"app/organization/{mod}/infrastructure/repository.py"
        path = _write(
            tmp_path,
            rel,
            (
                "from sqlalchemy import text\n"
                "def bad(conn):\n"
                "    return conn.execute(text('SELECT 1'))\n"
            ),
        )
        assert classify_file(rel) == "infrastructure_repository"
        assert "ARCH904" in _rules(scan_file(path, rel))

    # 2. Isolation repository remains allowlisted for ARCH904 (PostgreSQL pg_class/SAVEPOINT proof)
    iso_rel = "app/organization/isolation/infrastructure/repository.py"
    iso_path = _write(
        tmp_path,
        iso_rel,
        (
            "from sqlalchemy import text\n"
            "def rls_probe(conn):\n"
            "    return conn.execute(text('SELECT 1'))\n"
        ),
    )
    assert "ARCH904" not in _rules(scan_file(iso_path, iso_rel))

    # 3. Cross-module internal import inside organization triggers ARCH901
    bad_org_rel = "app/organization/workspace/application/service.py"
    bad_org_path = _write(
        tmp_path,
        bad_org_rel,
        "from app.modules.commerce.infrastructure.repository import SqlAlchemyCommerceRepository\n",
    )
    assert "ARCH901" in _rules(scan_file(bad_org_path, bad_org_rel))

    bad_iso_rel = "app/organization/isolation/application/service.py"
    bad_iso_path = _write(
        tmp_path,
        bad_iso_rel,
        "from app.platform.billing.infrastructure.repository import SqlAlchemyBillingRepository\n",
    )
    assert "ARCH901" in _rules(scan_file(bad_iso_path, bad_iso_rel))

    # 4. Exporting ORM models in an organization public.py triggers ARCH905
    bad_pub_rel = "app/organization/kanban/public.py"
    bad_pub_path = _write(
        tmp_path,
        bad_pub_rel,
        "from app.organization.kanban.infrastructure.models import KanbanTaskModel\n",
    )
    assert classify_file(bad_pub_rel) == "module_public_gateway"
    assert "ARCH905" in _rules(scan_file(bad_pub_path, bad_pub_rel))


def test_module_read_bridges_thread_conn_and_guard_missing_tables(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Blog/commerce/lookup read bridges reuse caller conn and guard absent module tables."""
    kuro = _kuro_ctx()

    def _forbid_new_session(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("Bridge method opened a second company_session instead of using conn")

    # 1. With an active conn, none of the 7 read bridges may open a nested company_session
    with company_session(kuro) as conn:
        monkeypatch.setattr(
            "app.modules.blog.infrastructure.repository.company_session",
            _forbid_new_session,
        )
        monkeypatch.setattr(
            "app.modules.commerce.infrastructure.catalog_repository.company_session",
            _forbid_new_session,
        )
        monkeypatch.setattr(
            "app.modules.lookup.infrastructure.repository.company_session",
            _forbid_new_session,
        )

        blog_brief = blog_public.list_published_blog_posts_brief(kuro, limit=2, conn=conn)
        blog_portal, blog_total = blog_public.list_published_blog_posts_for_portal(
            kuro, limit=2, conn=conn
        )
        blog_all, blog_all_total = blog_public.list_published_blog_posts_for_portal(kuro, conn=conn)
        assert len(blog_brief) <= 2
        assert len(blog_portal) <= 2 and blog_total >= len(blog_portal)
        assert blog_all_total == len(blog_all)

        cats = commerce_public.list_public_categories(kuro, conn=conn)
        featured = commerce_public.list_public_featured_products(kuro, limit=2, conn=conn)
        prod_lim, prod_lim_total = commerce_public.list_public_products_for_portal(
            kuro, active_only=True, limit=2, conn=conn
        )
        prod_all, prod_all_total = commerce_public.list_public_products_for_portal(kuro, conn=conn)
        assert len(cats) >= 1
        assert len(featured) <= 2
        assert len(prod_lim) <= 2 and prod_lim_total >= len(prod_lim)
        assert prod_all_total == len(prod_all)

        lkp_brief = lookup_public.list_public_lookup_records_brief(kuro, limit=2, conn=conn)
        lkp_lim, lkp_lim_total = lookup_public.list_public_lookup_records_for_portal(
            kuro, limit=2, conn=conn
        )
        lkp_all, lkp_all_total = lookup_public.list_public_lookup_records_for_portal(
            kuro, conn=conn
        )
        assert len(lkp_brief) <= 2
        assert len(lkp_lim) <= 2 and lkp_lim_total >= len(lkp_lim)
        assert lkp_all_total == len(lkp_all)

    monkeypatch.undo()

    # 2. On a starter tenant without commerce/lookup tables (and with blog dropped),
    # all 7 read bridges cleanly return empty results without UndefinedTable errors
    with _ephemeral_starter_company() as starter_ctx:
        with owner_transaction() as owner_conn:
            owner_conn.execute(text(f"DROP TABLE IF EXISTS {starter_ctx.schema_name}.blog_posts"))

        assert blog_public.list_published_blog_posts_brief(starter_ctx, limit=3) == []
        assert blog_public.list_published_blog_posts_for_portal(starter_ctx, limit=3) == ([], 0)
        assert blog_public.list_published_blog_posts_for_portal(starter_ctx) == ([], 0)

        assert commerce_public.list_public_categories(starter_ctx) == []
        assert commerce_public.list_public_featured_products(starter_ctx, limit=4) == []
        assert commerce_public.list_public_products_for_portal(starter_ctx, limit=4) == ([], 0)
        assert commerce_public.list_public_products_for_portal(starter_ctx) == ([], 0)

        assert lookup_public.list_public_lookup_records_brief(starter_ctx, limit=3) == []
        assert lookup_public.list_public_lookup_records_for_portal(starter_ctx, limit=3) == ([], 0)
        assert lookup_public.list_public_lookup_records_for_portal(starter_ctx) == ([], 0)
