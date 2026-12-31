from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from scripts.check_architecture import Violation, classify_file, scan_file
from sqlalchemy import delete, insert, select, text

from app.organization.audit import public as audit_public
from app.organization.audit.infrastructure.models import OutboxEventModel
from app.organization.branches import public as branches_public
from app.organization.branches.infrastructure.models import BranchModel
from app.organization.identity import public as identity_public
from app.organization.identity.infrastructure.models import CompanyMembershipModel, UserModel
from app.platform.companies import public as companies_public
from app.shared_kernel.domain.exceptions import ConflictError, TenantIsolationError
from app.shared_kernel.infrastructure.db.idempotency_repository import (
    SqlAlchemyIdempotencyRepository,
)
from app.shared_kernel.infrastructure.db.models import (
    IdempotencyKeyModel,
    PlatformIdempotencyKeyModel,
)
from app.shared_kernel.infrastructure.db.orm import ControlBase, TenantBase, orm_session
from app.shared_kernel.infrastructure.db.pg_introspection import (
    is_transaction_read_only,
    sample_table_rows_readonly,
    table_exists,
)
from app.shared_kernel.infrastructure.db.session import (
    company_read_only_session,
    company_session,
    control_session,
    owner_company_read_session,
)
from app.shared_kernel.infrastructure.realtime.dynamic_outbox_queue import dynamic_outbox_queue
from app.shared_kernel.infrastructure.security.jwt_service import hash_password


def _write(root: Path, rel_path: str, content: str) -> Path:
    file_path = root / rel_path
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_text(content, encoding="utf-8")
    return file_path


def _rules(violations: list[Violation]) -> set[str]:
    return {v.rule for v in violations}


def test_orm_bases_and_dual_plane_schema_translate_map_in_single_company_session() -> None:
    assert ControlBase.metadata.schema == "public"
    assert TenantBase.metadata.schema == "tenant"

    active_companies = companies_public.list_active_companies()
    assert len(active_companies) >= 2
    ctx_kuro = companies_public.get_company_by_slug("kuro-group")
    other_slug = next(str(c["slug"]) for c in active_companies if str(c["slug"]) != "kuro-group")
    ctx_other = companies_public.get_company_by_slug(other_slug)
    assert ctx_kuro is not None
    assert ctx_other is not None

    with company_session(ctx_kuro) as conn:
        # Pending outbox dispatch list is attached to the yielded translated connection
        pending = conn.info.get("pending_outbox_dispatches")
        assert isinstance(pending, list)

        session = orm_session(conn)
        assert session.autoflush is False
        assert session.expire_on_commit is False

        # Dual-plane query in the same transaction:
        # TenantBase -> company_kuro_group.branches, ControlBase -> public.users
        kuro_branches = session.scalars(select(BranchModel)).all()
        assert len(kuro_branches) >= 1
        assert all(b.company_id == ctx_kuro.company_id for b in kuro_branches)

        owner_user = session.scalar(select(UserModel).where(UserModel.email == "owner@kuro.dev"))
        assert owner_user is not None
        assert owner_user.email == "owner@kuro.dev"

        # FORCE RLS prevents seeing another tenant's rows even when queried explicitly
        leaked = session.scalars(
            select(BranchModel).where(BranchModel.company_id == ctx_other.company_id)
        ).all()
        assert leaked == []

    # Verify read-only sessions also apply schema_translate_map cleanly
    with company_read_only_session(ctx_other) as ro_conn:
        other_branches = orm_session(ro_conn).scalars(select(BranchModel)).all()
        assert len(other_branches) >= 1
        assert all(b.company_id == ctx_other.company_id for b in other_branches)

    with owner_company_read_session(ctx_kuro) as owner_ro_conn:
        owner_branches = orm_session(owner_ro_conn).scalars(select(BranchModel)).all()
        assert len(owner_branches) >= 1
        assert all(b.company_id == ctx_kuro.company_id for b in owner_branches)


def test_pg_introspection_safety_and_readonly_enforcement() -> None:
    ctx = companies_public.get_company_by_slug("kuro-group")
    assert ctx is not None

    with company_read_only_session(ctx) as ro_conn:
        assert is_transaction_read_only(ro_conn) is True
        assert table_exists(ro_conn, ctx.schema_name, "branches") is True
        assert table_exists(ro_conn, ctx.schema_name, "definitely_missing_table_xyz") is False
        assert table_exists(ro_conn, "public", "users") is True

        rows = sample_table_rows_readonly(ro_conn, ctx.schema_name, "branches", 1)
        assert len(rows) == 1
        assert "code" in rows[0]

        missing_rows = sample_table_rows_readonly(
            ro_conn, ctx.schema_name, "definitely_missing_table_xyz", 5
        )
        assert missing_rows == []

        with pytest.raises(ValueError):
            table_exists(ro_conn, "company_bad; DROP TABLE users", "branches")
        with pytest.raises(ValueError):
            table_exists(ro_conn, ctx.schema_name, "branches; DROP TABLE users")
        with pytest.raises(ValueError):
            sample_table_rows_readonly(ro_conn, "public", "users", 5)
        with pytest.raises(ValueError):
            sample_table_rows_readonly(ro_conn, ctx.schema_name, "123invalid", 5)

    with company_session(ctx) as rw_conn:
        assert is_transaction_read_only(rw_conn) is False
        with pytest.raises(TenantIsolationError):
            sample_table_rows_readonly(rw_conn, ctx.schema_name, "branches", 5)


def test_idempotency_repository_orm_parity_tenant_and_platform() -> None:
    ctx = companies_public.get_company_by_slug("kuro-group")
    assert ctx is not None

    repo = SqlAlchemyIdempotencyRepository()
    tenant_key = f"wave1-idem-tenant-{uuid4()}"
    platform_key = f"wave1-idem-platform-{uuid4()}"
    req_hash = hashlib.sha256(b'{"sku":"TEST"}').hexdigest()
    other_hash = hashlib.sha256(b'{"sku":"OTHER"}').hexdigest()

    try:
        # Tenant idempotency lifecycle
        assert repo.begin_request(tenant_key, "POST", "/api/admin/branches", req_hash, ctx=ctx) == (
            "acquired",
            None,
            None,
        )
        with pytest.raises(ConflictError, match="in progress"):
            repo.begin_request(tenant_key, "POST", "/api/admin/branches", req_hash, ctx=ctx)
        with pytest.raises(ConflictError, match="different request payload"):
            repo.begin_request(tenant_key, "POST", "/api/admin/branches", other_hash, ctx=ctx)

        payload_id = uuid4()
        repo.complete_request(tenant_key, 201, {"id": payload_id, "ok": True}, ctx=ctx)
        state, status_code, body = repo.begin_request(
            tenant_key, "POST", "/api/admin/branches", req_hash, ctx=ctx
        )
        assert state == "replayed"
        assert status_code == 201
        assert body == {"id": str(payload_id), "ok": True}

        # Tenant abort allows immediate re-acquire
        abort_key = f"wave1-idem-abort-{uuid4()}"
        try:
            assert repo.begin_request(
                abort_key, "POST", "/api/admin/branches", req_hash, ctx=ctx
            ) == ("acquired", None, None)
            repo.abort_request(abort_key, ctx=ctx)
            assert repo.begin_request(
                abort_key, "POST", "/api/admin/branches", req_hash, ctx=ctx
            ) == ("acquired", None, None)
        finally:
            with company_session(ctx) as conn:
                conn.execute(
                    delete(IdempotencyKeyModel).where(
                        IdempotencyKeyModel.idempotency_key == abort_key
                    )
                )

        # Platform idempotency lifecycle
        assert repo.begin_request(
            platform_key, "POST", "/api/platform/companies", req_hash, ctx=None
        ) == ("acquired", None, None)
        with pytest.raises(ConflictError, match="in progress"):
            repo.begin_request(platform_key, "POST", "/api/platform/companies", req_hash, ctx=None)
        repo.complete_request(platform_key, 201, {"slug": "demo"}, ctx=None)
        p_state, p_status, p_body = repo.begin_request(
            platform_key, "POST", "/api/platform/companies", req_hash, ctx=None
        )
        assert (p_state, p_status, p_body) == ("replayed", 201, {"slug": "demo"})
    finally:
        with company_session(ctx) as conn:
            conn.execute(
                delete(IdempotencyKeyModel).where(IdempotencyKeyModel.idempotency_key == tenant_key)
            )
        with control_session() as conn:
            conn.execute(
                delete(PlatformIdempotencyKeyModel).where(
                    PlatformIdempotencyKeyModel.idempotency_key == platform_key
                )
            )


def test_core_public_gateways_batch_lookups_and_atomic_rollback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = companies_public.get_company_by_slug("kuro-group")
    assert ctx is not None

    # 1. Branches public gateway
    active_branches = branches_public.list_active_branches(ctx)
    assert len(active_branches) >= 1
    assert branches_public.count_branches(ctx) >= len(active_branches)

    default_branch = branches_public.get_default_branch(ctx)
    assert default_branch is not None
    ensured_branch = branches_public.ensure_default_branch(ctx)
    assert ensured_branch["id"] == default_branch["id"]

    branch_ids = [UUID(b["id"]) for b in active_branches]
    branch_map = branches_public.get_branches_by_ids(ctx, branch_ids)
    assert set(branch_map.keys()) == set(branch_ids)
    assert branches_public.get_branch_by_id(ctx, branch_ids[0]) is not None
    assert branches_public.get_branch_by_id(ctx, uuid4()) is None

    # 2. Identity public gateway (reads + temp maintenance lifecycle)
    owner = identity_public.get_user_by_email("owner@kuro.dev")
    assert owner is not None
    owner_uid = UUID(owner["id"])
    assert identity_public.get_user_by_id(owner_uid) is not None
    users_map = identity_public.get_users_by_ids([owner_uid])
    assert owner_uid in users_map
    assert users_map[owner_uid]["email"] == "owner@kuro.dev"

    principal = identity_public.load_principal_by_user_id(owner_uid)
    assert principal is not None
    assert principal.email == "owner@kuro.dev"
    assert "kuro-group" in principal.memberships

    brief_members = identity_public.list_company_members_brief(ctx.company_id)
    assert any(m["email"] == "owner@kuro.dev" for m in brief_members)

    temp_email = f"wave1-temp-{uuid4().hex[:8]}@kuro.dev"
    temp_uid: UUID | None = None
    try:
        expires_at = datetime.now(UTC) + timedelta(hours=12)
        tech = identity_public.upsert_temp_maintenance_membership(
            company_id=ctx.company_id,
            email=temp_email,
            full_name="Wave1 Temp Tech",
            password_hash=hash_password("TempPass123!"),
            expires_at=expires_at,
            notes="wave1 test",
        )
        temp_uid = UUID(tech["user_id"])
        listed = identity_public.list_temp_maintenance_memberships(ctx.company_id)
        assert any(t["user_id"] == str(temp_uid) and t["status"] == "active" for t in listed)

        revoked = identity_public.revoke_temp_maintenance_membership(ctx.company_id, temp_uid)
        assert revoked is not None
        assert revoked["status"] == "revoked"
    finally:
        if temp_uid is not None:
            with control_session() as conn:
                conn.execute(
                    delete(CompanyMembershipModel).where(CompanyMembershipModel.user_id == temp_uid)
                )
                conn.execute(delete(UserModel).where(UserModel.id == temp_uid))

    # 3. Audit & Outbox public gateway: rollback suppresses dispatch; commit dispatches once
    dispatched: list[tuple[str, str | None]] = []

    def _capture_dispatch(slug: str, event_id: str | None = None) -> str | None:
        dispatched.append((slug, event_id))
        return "captured"

    monkeypatch.setattr(dynamic_outbox_queue, "dispatch_if_enabled", _capture_dispatch)

    rollback_marker = f"wave1-rollback-{uuid4().hex[:10]}"
    with pytest.raises(RuntimeError, match="boom-rollback"), company_session(ctx) as conn:
        audit_public.record_audit_event(
            ctx,
            actor_email="owner@kuro.dev",
            actor_role="company_owner",
            action="wave1.rollback_test",
            resource_type="test_probe",
            resource_id=rollback_marker,
            branch_id=branch_ids[0],
            metadata={"marker": rollback_marker},
            conn=conn,
        )
        audit_public.enqueue_outbox_event(
            ctx,
            aggregate_type="test_probe",
            aggregate_id=rollback_marker,
            event_type="wave1.rollback_event",
            payload={"marker": rollback_marker},
            conn=conn,
        )
        raise RuntimeError("boom-rollback")

    assert dispatched == [], "Outbox dispatch must be suppressed when transaction rolls back"
    recent_logs = audit_public.list_recent_audit_logs(ctx, limit=50, action="wave1.rollback_test")
    assert all(log["resource_id"] != rollback_marker for log in recent_logs)
    recent_outbox = audit_public.list_recent_outbox_events(ctx, limit=50)
    assert all(ev["aggregate_id"] != rollback_marker for ev in recent_outbox)

    assert audit_public.count_audit_logs(ctx) >= 0

    class _StubMail:
        def __init__(self) -> None:
            self.sent: list[dict[str, str]] = []

        def send_email(
            self,
            to_email: str,
            subject: str,
            body_text: str,
            html_body: str | None = None,
        ) -> dict[str, object]:
            self.sent.append({"to": to_email, "subject": subject, "body": body_text})
            return {"delivered": True}

    stub_mail = _StubMail()
    probe_id = f"wave1-outbox-{uuid4().hex[:8]}"
    with company_session(ctx) as conn:
        ev = audit_public.enqueue_outbox_event(
            ctx,
            aggregate_type="test_probe",
            aggregate_id=probe_id,
            event_type="wave1.noop_event",
            payload={"probe": probe_id},
            conn=conn,
        )
    ev_uuid = UUID(str(ev["id"]))
    assert dispatched == [(ctx.slug, str(ev_uuid))], (
        "Committed company_session must invoke post-commit outbox dispatch exactly once"
    )
    try:
        # Malformed target_event_id must return zero counts and NOT drain pending events
        bad_res = audit_public.relay_outbox_events(
            ctx,
            max_batch=10,
            target_event_id="not-a-valid-uuid",
            mail=stub_mail,
        )
        assert bad_res == {"relayed_count": 0, "failed_count": 0, "dead_lettered_count": 0}
        assert stub_mail.sent == []

        # Single-event relay processes our probe event cleanly without touching unrelated rows
        assert audit_public.process_single_outbox_event(ctx, ev_uuid, mail=stub_mail) is True
        assert audit_public.process_pending_outbox(ctx, limit=0, mail=stub_mail) == 0
    finally:
        with company_session(ctx) as conn:
            conn.execute(delete(OutboxEventModel).where(OutboxEventModel.id == ev_uuid))


def test_identity_excludes_non_active_companies_and_protects_permanent_members() -> None:
    ctx = companies_public.get_company_by_slug("kuro-group")
    assert ctx is not None

    # 1. Suspended company must be excluded from AuthPrincipal.memberships
    temp_company_id = uuid4()
    temp_slug = f"suspended-{uuid4().hex[:8]}"
    temp_schema = f"company_{temp_slug.replace('-', '_')}"
    temp_user_id = uuid4()
    temp_email = f"suspended-user-{uuid4().hex[:8]}@example.test"
    try:
        with control_session() as conn:
            conn.execute(
                text(
                    "INSERT INTO public.companies "
                    "(id, slug, name, industry, schema_name, owner_email, status) "
                    "VALUES (:id, :slug, :name, 'tech', :sname, :email, 'suspended')"
                ),
                {
                    "id": temp_company_id,
                    "slug": temp_slug,
                    "name": "Suspended Test Co",
                    "sname": temp_schema,
                    "email": temp_email,
                },
            )
            conn.execute(
                insert(UserModel).values(
                    id=temp_user_id,
                    email=temp_email,
                    full_name="Suspended User",
                    password_hash=hash_password("TempPass123!"),
                    is_platform_admin=False,
                )
            )
            conn.execute(
                insert(CompanyMembershipModel).values(
                    id=uuid4(),
                    user_id=temp_user_id,
                    company_id=temp_company_id,
                    role="company_owner",
                    branch_id=None,
                    is_temp_maintenance=False,
                )
            )

        principal = identity_public.load_principal_by_user_id(temp_user_id)
        assert principal is not None
        assert temp_slug not in principal.memberships
        assert principal.memberships == {}
    finally:
        with control_session() as conn:
            conn.execute(
                delete(CompanyMembershipModel).where(CompanyMembershipModel.user_id == temp_user_id)
            )
            conn.execute(delete(UserModel).where(UserModel.id == temp_user_id))
            conn.execute(
                text("DELETE FROM public.companies WHERE id = :id"),
                {"id": temp_company_id},
            )

    # 2. upsert_temp_maintenance_membership must reject permanent members without mutating them
    owner = identity_public.get_user_by_email("owner@kuro.dev")
    assert owner is not None
    owner_uid = UUID(owner["id"])
    before_principal = identity_public.load_principal_by_user_id(owner_uid)
    assert before_principal is not None
    assert before_principal.memberships["kuro-group"].role.value == "company_owner"

    with pytest.raises(ConflictError, match="permanent team member"):
        identity_public.upsert_temp_maintenance_membership(
            company_id=ctx.company_id,
            email="owner@kuro.dev",
            full_name="Hijack Attempt",
            password_hash=hash_password("HijackPass123!"),
            expires_at=datetime.now(UTC) + timedelta(hours=1),
            notes="should fail",
        )

    after_principal = identity_public.load_principal_by_user_id(owner_uid)
    assert after_principal is not None
    assert after_principal.memberships["kuro-group"].role.value == "company_owner"
    assert after_principal.memberships["kuro-group"].is_temp_maintenance is False


def test_wave1_architecture_rules_classify_and_negative_ast(tmp_path: Path) -> None:
    # New file roles
    assert classify_file("app/organization/branches/infrastructure/models.py") == (
        "infrastructure_models"
    )
    assert classify_file("app/shared_kernel/infrastructure/db/models.py") == (
        "infrastructure_models"
    )
    assert classify_file("app/organization/branches/public.py") == "module_public_gateway"
    assert classify_file("app/platform/companies/public.py") == "module_public_gateway"
    assert classify_file("app/shared_kernel/domain/gateway_registry.py") == "domain"

    # ARCH902: shared_kernel must never import business modules or bootstrap
    for snippet in (
        "from app.platform.companies.infrastructure.repository import (\n"
        "    SqlAlchemyCompanyRepository,\n"
        ")\n",
        "from app.organization.audit.public import record_audit_event\n",
        "import app.modules.commerce\n",
        "from app.bootstrap.app_factory import create_app\n",
    ):
        rel = "app/shared_kernel/presentation/dependencies.py"
        path = _write(tmp_path, rel, snippet)
        assert "ARCH902" in _rules(scan_file(path, rel)), f"Expected ARCH902 for:\n{snippet}"

    # ARCH903: runtime modules must not import app.bootstrap
    bad_boot = _write(
        tmp_path,
        "app/organization/branches/application/service.py",
        "from app.bootstrap.seed import bootstrap_and_seed\n",
    )
    assert "ARCH903" in _rules(
        scan_file(bad_boot, "app/organization/branches/application/service.py")
    )

    # ARCH905: public.py gateway restrictions
    pub_rel = "app/organization/branches/public.py"
    for snippet in (
        "from fastapi import HTTPException\n",
        "from pydantic import BaseModel\n",
        "from sqlalchemy import text\n",
        "from app.organization.branches.infrastructure.models import BranchModel\n",
        (
            "from app.shared_kernel.infrastructure.db.orm import TenantBase\n"
            "class BadLeak(TenantBase):\n"
            "    pass\n"
        ),
    ):
        path = _write(tmp_path, pub_rel, snippet)
        assert "ARCH905" in _rules(scan_file(path, pub_rel)), f"Expected ARCH905 for:\n{snippet}"

    # ARCH901: Wave 1 module boundary enforcement (direct & relative cross-module imports)
    audit_repo_rel = "app/organization/audit/infrastructure/repository.py"
    for bad_import in (
        "from app.organization.branches.infrastructure.repository import (\n"
        "    SqlAlchemyBranchRepository,\n"
        ")\n",
        "from app.organization.branches.infrastructure.models import BranchModel\n",
        "from ...branches.infrastructure.repository import SqlAlchemyBranchRepository\n",
        "from app.platform.companies.infrastructure.repository import (\n"
        "    SqlAlchemyCompanyRepository,\n"
        ")\n",
    ):
        path = _write(tmp_path, audit_repo_rel, bad_import)
        assert "ARCH901" in _rules(scan_file(path, audit_repo_rel)), (
            f"Expected ARCH901 for:\n{bad_import}"
        )

    good_audit = _write(
        tmp_path,
        audit_repo_rel,
        (
            "from app.organization.branches.public import get_branches_by_ids\n"
            "from app.organization.audit.infrastructure.models import AuditLogModel\n"
            "from app.shared_kernel.infrastructure.db.session import company_session\n"
        ),
    )
    assert scan_file(good_audit, audit_repo_rel) == []

    # ARCH904: No sqlalchemy.text in Wave 1 ORM-migrated repositories & models
    for rel in (
        "app/shared_kernel/infrastructure/db/idempotency_repository.py",
        "app/shared_kernel/infrastructure/security/principal_repository.py",
        "app/organization/branches/infrastructure/repository.py",
        "app/organization/audit/infrastructure/repository.py",
        "app/organization/identity/infrastructure/repository.py",
        "app/organization/branches/infrastructure/models.py",
    ):
        path = _write(
            tmp_path,
            rel,
            "from sqlalchemy import text\ndef bad() -> object:\n    return text('SELECT 1')\n",
        )
        assert "ARCH904" in _rules(scan_file(path, rel)), f"Expected ARCH904 for {rel}"
