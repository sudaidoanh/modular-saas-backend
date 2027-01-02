from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest

from app.organization.audit import application as audit_app_pkg
from app.organization.audit.application import outbox_worker_cli
from app.organization.audit.application.service import (
    AuditApplicationService,
    OutboxRelayApplicationService,
)
from app.organization.audit.infrastructure.repository import (
    SqlAlchemyAuditRepository,
    SqlAlchemyOutboxRepository,
)
from app.organization.branches.application.service import BranchApplicationService
from app.organization.branches.domain.rules import assert_branch_quota_available
from app.organization.branches.infrastructure.repository import SqlAlchemyBranchRepository
from app.organization.customer_portal.application.service import CustomerPortalApplicationService
from app.organization.customer_portal.domain.rules import (
    hash_customer_otp,
    normalize_customer_portal_email,
    validate_otp_max_failed_attempts,
)
from app.organization.customer_portal.infrastructure.repository import (
    SqlAlchemyCustomerPortalRepository,
)
from app.organization.identity.application.service import IdentityApplicationService
from app.organization.identity.domain.rules import (
    assert_login_realm_allowed,
    serialize_principal,
    validate_login_realm,
)
from app.organization.identity.infrastructure.repository import SqlAlchemyIdentityRepository
from app.organization.isolation.application.service import IsolationApplicationService
from app.organization.kanban.application.service import TenantKanbanApplicationService
from app.organization.kanban.infrastructure.repository import SqlAlchemyTenantKanbanRepository
from app.organization.maintenance.application.service import MaintenanceApplicationService
from app.organization.maintenance.domain.rules import (
    MAX_MAINTENANCE_TTL_HOURS,
    validate_maintenance_ttl_days,
    validate_maintenance_ttl_hours,
    validate_readonly_module_scope,
)
from app.organization.maintenance.infrastructure.repository import (
    SqlAlchemyMaintenanceRepository,
)
from app.organization.messaging.application.service import TenantMessagingApplicationService
from app.organization.messaging.infrastructure.repository import (
    SqlAlchemyTenantMessagingRepository,
)
from app.organization.workspace.application.service import WorkspaceApplicationService
from app.organization.workspace.infrastructure.repository import SqlAlchemyWorkspaceRepository
from app.shared_kernel.domain.constants import (
    DEFAULT_TECH_TTL_DAYS,
    MAX_TECH_TTL_DAYS,
    ModuleKey,
    Role,
)
from app.shared_kernel.domain.exceptions import (
    AuthenticationError,
    AuthorizationError,
    ForbiddenRoleError,
    NotFoundError,
    RateLimitError,
    ValidationError,
)
from app.shared_kernel.domain.ports import (
    MailPort,
    QueueMessage,
    StoredObject,
    TransactionHandle,
)
from app.shared_kernel.domain.value_objects import (
    AuthPrincipal,
    CompanyContext,
    MembershipClaim,
)


def _make_ctx(
    *,
    slug: str = "pure-org",
    max_branches: int = 3,
    enabled_modules: frozenset[ModuleKey] = frozenset(ModuleKey),
) -> CompanyContext:
    return CompanyContext(
        company_id=uuid4(),
        slug=slug,
        name="Pure Org Co",
        industry="retail",
        schema_name=f"tenant_{slug.replace('-', '_')}",
        plan_code="growth",
        enabled_modules=enabled_modules,
        max_branches=max_branches,
        owner_email="owner@pure-org.test",
    )


def _make_principal(
    slug: str = "pure-org",
    *,
    role: Role = Role.COMPANY_OWNER,
    is_platform_admin: bool = False,
    branch_id: str | None = None,
    email: str = "owner@pure-org.test",
) -> AuthPrincipal:
    memberships = (
        {} if is_platform_admin else {slug: MembershipClaim(role=role, branch_id=branch_id)}
    )
    return AuthPrincipal(
        user_id=uuid4(),
        email=email,
        full_name="Pure Actor",
        is_platform_admin=is_platform_admin,
        memberships=memberships,
    )


# ---------------------------------------------------------------------------
# Shared Fake Ports (Zero DB, Zero Redis, Zero FastAPI)
# ---------------------------------------------------------------------------


class _FakeNotificationHub:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []
        self.evicted_users: list[str] = []
        self.updated_expiries: list[tuple[str, datetime | None]] = []
        self.marked_read_channels: list[str] = []

    def publish(
        self,
        channel: str,
        event_type: str,
        title: str,
        message: str,
        *,
        severity: str = "info",
        metadata: dict[str, Any] | None = None,
        target_user_ids: Iterable[str] | None = None,
        exclude_roles: Iterable[str] | None = None,
    ) -> dict[str, Any]:
        ev = {
            "channel": channel,
            "event_type": event_type,
            "title": title,
            "message": message,
            "severity": severity,
            "metadata": metadata or {},
            "target_user_ids": list(target_user_ids) if target_user_ids is not None else None,
            "exclude_roles": list(exclude_roles) if exclude_roles is not None else None,
        }
        self.events.append(ev)
        return ev

    def publish_platform(
        self,
        event_type: str,
        title: str,
        message: str,
        *,
        severity: str = "info",
        metadata: dict[str, Any] | None = None,
        target_user_ids: Iterable[str] | None = None,
        exclude_roles: Iterable[str] | None = None,
    ) -> dict[str, Any]:
        return self.publish(
            "platform",
            event_type,
            title,
            message,
            severity=severity,
            metadata=metadata,
            target_user_ids=target_user_ids,
            exclude_roles=exclude_roles,
        )

    def publish_tenant(
        self,
        company_slug: str,
        event_type: str,
        title: str,
        message: str,
        *,
        severity: str = "info",
        metadata: dict[str, Any] | None = None,
        target_user_ids: Iterable[str] | None = None,
        exclude_roles: Iterable[str] | None = None,
    ) -> dict[str, Any]:
        return self.publish(
            f"tenant:{company_slug}",
            event_type,
            title,
            message,
            severity=severity,
            metadata=metadata,
            target_user_ids=target_user_ids,
            exclude_roles=exclude_roles,
        )

    def list_notifications(
        self,
        channel: str,
        limit: int = 30,
        *,
        user_id: str | None = None,
        role: str | None = None,
    ) -> list[dict[str, Any]]:
        _ = user_id, role
        return [e for e in self.events if e["channel"] == channel][:limit]

    def mark_all_read(self, channel: str) -> int:
        self.marked_read_channels.append(channel)
        return len([e for e in self.events if e["channel"] == channel])

    def unread_count(
        self,
        channel: str,
        *,
        user_id: str | None = None,
        role: str | None = None,
    ) -> int:
        _ = user_id, role
        return len([e for e in self.events if e["channel"] == channel])

    def connection_stats(self) -> dict[str, int]:
        return {"total": 0}

    def evict_user(
        self,
        user_id: str,
        code: int = 4401,
        reason: str = "Session expired or revoked",
    ) -> int:
        _ = code, reason
        self.evicted_users.append(user_id)
        return 1

    def update_user_expiry(self, user_id: str, expires_at: datetime | None) -> int:
        self.updated_expiries.append((user_id, expires_at))
        return 1

    def get_pubsub_status(self) -> dict[str, Any]:
        return {"enabled": False, "active": False}


class _FakeCacheService:
    def __init__(self) -> None:
        self.store: dict[tuple[str, str], Any] = {}

    def get_json(self, namespace: str, key: str) -> Any | None:
        return self.store.get((namespace, key))

    def set_json(self, namespace: str, key: str, value: Any, *, ttl_seconds: int) -> bool:
        _ = ttl_seconds
        self.store[(namespace, key)] = value
        return True

    def delete(self, namespace: str, key: str) -> None:
        self.store.pop((namespace, key), None)

    def delete_pattern(self, namespace: str, pattern: str) -> int:
        prefix = pattern.rstrip("*")
        keys = [k for k in self.store if k[0] == namespace and k[1].startswith(prefix)]
        for k in keys:
            del self.store[k]
        return len(keys)

    def get_metrics(self, *, connected: bool | None = None) -> dict[str, Any]:
        return {"enabled": True, "connected": bool(connected)}


class _FakeRateLimiter:
    def __init__(self, *, allow: bool = True, retry_after: int = 42) -> None:
        self.allow = allow
        self.retry_after = retry_after
        self.calls: list[tuple[str, str, int, int]] = []

    @property
    def backend_name(self) -> str:
        return "memory"

    def check_and_record(
        self,
        bucket: str,
        key: str,
        limit: int,
        window_seconds: int = 60,
    ) -> tuple[bool, int]:
        self.calls.append((bucket, key, limit, window_seconds))
        return (True, 0) if self.allow else (False, self.retry_after)


class _FakeSettings:
    def __init__(
        self,
        *,
        rate_limit_enabled: bool = True,
        login_rate_limit_max: int = 5,
        otp_rate_limit_max: int = 5,
        otp_max_failed_attempts: int = 5,
        allow_sandbox_otp_hint: bool = True,
    ) -> None:
        self._rate_limit_enabled = rate_limit_enabled
        self._login_rate_limit_max = login_rate_limit_max
        self._otp_rate_limit_max = otp_rate_limit_max
        self._otp_max_failed_attempts = otp_max_failed_attempts
        self._allow_sandbox_otp_hint = allow_sandbox_otp_hint

    @property
    def environment(self) -> str:
        return "test"

    @property
    def rate_limit_enabled(self) -> bool:
        return self._rate_limit_enabled

    @property
    def login_rate_limit_max(self) -> int:
        return self._login_rate_limit_max

    @property
    def otp_rate_limit_max(self) -> int:
        return self._otp_rate_limit_max

    @property
    def otp_max_failed_attempts(self) -> int:
        return self._otp_max_failed_attempts

    @property
    def allow_sandbox_otp_hint(self) -> bool:
        return self._allow_sandbox_otp_hint

    @property
    def aws_jwt_secret_name(self) -> str:
        return "msb/test/jwt"

    @property
    def mailpit_ui_url(self) -> str:
        return "http://localhost:8025"

    @property
    def cache_ttl_company_seconds(self) -> int:
        return 60

    @property
    def cache_ttl_principal_seconds(self) -> int:
        return 60

    @property
    def cache_ttl_workspace_seconds(self) -> int:
        return 60

    @property
    def cache_ttl_portal_seconds(self) -> int:
        return 60

    @property
    def cloud_provider(self) -> str:
        return "local"

    @property
    def queue_backend(self) -> str:
        return "memory"

    @property
    def jwt_expire_minutes(self) -> int:
        return 60


class _FakeMailPort:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.sent: list[dict[str, Any]] = []

    def send_email(
        self,
        to_email: str,
        subject: str,
        body_text: str,
        html_body: str | None = None,
    ) -> dict[str, Any]:
        if self.fail:
            raise RuntimeError("SMTP unavailable")
        item = {
            "to_email": to_email,
            "subject": subject,
            "body_text": body_text,
            "html_body": html_body,
        }
        self.sent.append(item)
        return {"delivered": True, "to": to_email}


class _FakeTokenService:
    def __init__(self, principals_by_token: dict[str, AuthPrincipal] | None = None) -> None:
        self._tokens = principals_by_token or {}

    def create_access_token(self, principal: AuthPrincipal) -> str:
        tok = f"tok:{principal.user_id}"
        self._tokens[tok] = principal
        return tok

    def decode_access_token(self, token: str) -> AuthPrincipal:
        if token not in self._tokens:
            raise AuthenticationError("Invalid token")
        return self._tokens[token]

    def create_customer_portal_token(
        self, company_slug: str, email: str, expire_minutes: int = 60
    ) -> str:
        _ = expire_minutes
        return f"portal:{company_slug}:{email}"

    def decode_customer_portal_token(self, token: str) -> tuple[str, str]:
        _, slug, email = token.split(":", 2)
        return slug, email


class _FakeStorage:
    provider_name = "fake"

    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], bytes] = {}

    def put_object(
        self, bucket_kind: str, key: str, data: bytes, content_type: str = "text/csv"
    ) -> StoredObject:
        self.objects[(bucket_kind, key)] = data
        return StoredObject(
            bucket=bucket_kind,
            key=key,
            content_type=content_type,
            size_bytes=len(data),
            provider=self.provider_name,
            location=f"fake://{bucket_kind}/{key}",
        )

    def get_object(self, bucket_kind: str, key: str) -> bytes:
        if (bucket_kind, key) not in self.objects:
            raise FileNotFoundError(key)
        return self.objects[(bucket_kind, key)]

    def health_info(self) -> dict[str, Any]:
        return {"provider": "fake"}


class _FakeQueue:
    provider_name = "fake"

    def enqueue(self, lane: str, payload: dict[str, Any]) -> str:
        _ = lane, payload
        return "msg-1"

    def receive(self, lane: str, max_messages: int = 5) -> list[QueueMessage]:
        _ = lane, max_messages
        return []

    def ack(self, lane: str, receipt_handle: str) -> None:
        _ = lane, receipt_handle

    def send_to_dlq(self, lane: str, payload: dict[str, Any], reason: str) -> str:
        _ = lane, payload, reason
        return "dlq-1"

    def list_dlq(self, lane: str) -> list[dict[str, Any]]:
        _ = lane
        return []


class _FakeSecrets:
    provider_name = "fake"

    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail

    def describe_secret(self, logical_name: str) -> dict[str, Any]:
        if self.fail:
            raise RuntimeError("secrets backend down")
        return {"provider": "fake", "name": logical_name, "status": "ok"}


class _FakeCloudServices:
    def __init__(self, *, fail_secrets: bool = False) -> None:
        self._storage = _FakeStorage()
        self._queue = _FakeQueue()
        self._secrets = _FakeSecrets(fail=fail_secrets)

    @property
    def provider(self) -> str:
        return "fake"

    @property
    def storage(self) -> _FakeStorage:
        return self._storage

    @property
    def queue(self) -> _FakeQueue:
        return self._queue

    @property
    def secrets(self) -> _FakeSecrets:
        return self._secrets


class _FakeRequestContext:
    def __init__(self) -> None:
        self.bound_slugs: list[str | None] = []

    def get_request_id(self) -> str | None:
        return "req-test-1"

    def get_company_slug(self) -> str | None:
        return self.bound_slugs[-1] if self.bound_slugs else None

    def get_actor_email(self) -> str | None:
        return None

    def sanitize_or_generate_request_id(self, raw: str | None) -> str:
        return raw or "req-gen"

    @contextmanager
    def bind_request_context(
        self,
        *,
        request_id: str | None = None,
        company_slug: str | None = None,
        actor_email: str | None = None,
    ) -> Iterator[str]:
        _ = actor_email
        self.bound_slugs.append(company_slug)
        yield request_id or "req-bound"


# ---------------------------------------------------------------------------
# 1. Branches: Pure Quota Rules + Fake Repository
# ---------------------------------------------------------------------------


class _FakeBranchRepo:
    def __init__(self, initial: list[dict[str, Any]] | None = None) -> None:
        self.branches: dict[UUID, dict[str, Any]] = {}
        self.count_active_calls = 0
        self.get_branch_calls = 0
        for item in initial or []:
            self.branches[UUID(str(item["id"]))] = dict(item)

    def get_branch(self, ctx: CompanyContext, branch_id: UUID) -> dict[str, Any]:
        _ = ctx
        self.get_branch_calls += 1
        if branch_id not in self.branches:
            raise NotFoundError(f"Branch '{branch_id}' not found")
        return dict(self.branches[branch_id])

    def get_branch_by_id(
        self, ctx: CompanyContext, branch_id: UUID, *, conn: TransactionHandle | None = None
    ) -> dict[str, Any] | None:
        _ = ctx, conn
        return dict(self.branches[branch_id]) if branch_id in self.branches else None

    def get_branches_by_ids(
        self,
        ctx: CompanyContext,
        branch_ids: Sequence[UUID],
        *,
        conn: TransactionHandle | None = None,
    ) -> dict[UUID, dict[str, Any]]:
        _ = ctx, conn
        return {bid: dict(self.branches[bid]) for bid in branch_ids if bid in self.branches}

    def search_branch_ids(
        self, ctx: CompanyContext, *, q: str, conn: TransactionHandle | None = None
    ) -> list[UUID]:
        _ = ctx, conn
        return [bid for bid, b in self.branches.items() if q.lower() in b["name"].lower()]

    def list_branches(
        self, ctx: CompanyContext, *, conn: TransactionHandle | None = None
    ) -> list[dict[str, Any]]:
        _ = ctx, conn
        return list(self.branches.values())

    def list_active_branches(
        self, ctx: CompanyContext, *, conn: TransactionHandle | None = None
    ) -> list[dict[str, Any]]:
        _ = ctx, conn
        return [b for b in self.branches.values() if b.get("is_active", True)]

    def count_branches(self, ctx: CompanyContext, *, conn: TransactionHandle | None = None) -> int:
        _ = ctx, conn
        return len(self.branches)

    def count_active_branches(
        self, ctx: CompanyContext, *, conn: TransactionHandle | None = None
    ) -> int:
        _ = ctx, conn
        self.count_active_calls += 1
        return sum(1 for b in self.branches.values() if b.get("is_active", True))

    def list_branches_paginated(
        self,
        ctx: CompanyContext,
        *,
        q: str | None = None,
        status: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        _ = ctx, q, status, page, page_size
        vals = list(self.branches.values())
        return vals, len(vals)

    def create_branch(self, ctx: CompanyContext, data: dict[str, Any]) -> dict[str, Any]:
        active_count = sum(1 for b in self.branches.values() if b.get("is_active", True))
        assert_branch_quota_available(active_count, ctx.max_branches, plan_code=ctx.plan_code)
        bid = uuid4()
        rec = {"id": str(bid), "is_active": True, **data}
        self.branches[bid] = rec
        return rec

    def update_branch(
        self, ctx: CompanyContext, branch_id: UUID, data: dict[str, Any]
    ) -> dict[str, Any]:
        existing = self.branches[branch_id]
        if data.get("is_active") is True and not bool(existing.get("is_active", False)):
            active_count = sum(1 for b in self.branches.values() if b.get("is_active", True))
            assert_branch_quota_available(active_count, ctx.max_branches, plan_code=ctx.plan_code)
        self.branches[branch_id] = {**existing, **data}
        return self.branches[branch_id]

    def archive_branch(self, ctx: CompanyContext, branch_id: UUID) -> dict[str, Any]:
        _ = ctx
        self.branches[branch_id]["is_active"] = False
        return self.branches[branch_id]

    def get_default_branch(
        self, ctx: CompanyContext, *, conn: TransactionHandle | None = None
    ) -> dict[str, Any] | None:
        _ = ctx, conn
        active = self.list_active_branches(ctx)
        return active[0] if active else None

    def ensure_default_branch(
        self, ctx: CompanyContext, *, conn: TransactionHandle | None = None
    ) -> dict[str, Any]:
        _ = conn
        default = self.get_default_branch(ctx)
        return (
            default
            if default is not None
            else self.create_branch(ctx, {"code": "HQ", "name": "HQ"})
        )

    def get_default_branch_id(self, ctx: CompanyContext) -> UUID:
        default = self.get_default_branch(ctx)
        assert default is not None
        return UUID(str(default["id"]))


def test_branches_quota_rule_and_pure_service() -> None:
    assert_branch_quota_available(0, 1, plan_code="starter")
    assert_branch_quota_available(2, 3, plan_code="growth")

    with pytest.raises(ValidationError, match="Branch limit reached \\(2\\) for plan 'growth'"):
        assert_branch_quota_available(2, 2, plan_code="growth")

    # Strict int checks reject bool & invalid bounds
    for bad_active, bad_max in [
        (True, 2),
        (False, 2),
        (0, True),
        (-1, 2),
        (0, 0),
    ]:
        with pytest.raises(ValidationError):
            assert_branch_quota_available(bad_active, bad_max)

    ctx = _make_ctx(max_branches=2)
    b1_id = uuid4()
    b1 = {"id": str(b1_id), "code": "HQ", "name": "HQ", "is_active": True}
    b_inactive_id = uuid4()
    b_inactive = {
        "id": str(b_inactive_id),
        "code": "OLD",
        "name": "Archived",
        "is_active": False,
    }
    repo = _FakeBranchRepo([b1, b_inactive])
    svc = BranchApplicationService(repo)

    # 1 active < max 2 -> succeeds in a single repository call (no redundant pre-check queries)
    created = svc.create_branch(ctx, {"code": "B2", "name": "Branch 2"})
    assert created["code"] == "B2"
    assert repo.count_active_calls == 0
    assert repo.get_branch_calls == 0

    # Now 2 active == max 2 -> create blocked by pure domain quota rule
    with pytest.raises(ValidationError, match="Branch limit reached"):
        svc.create_branch(ctx, {"code": "B3", "name": "Branch 3"})

    # Reactivating archived branch when already at quota -> blocked!
    with pytest.raises(ValidationError, match="Branch limit reached"):
        svc.update_branch(ctx, b_inactive_id, {"is_active": True})

    # Updating an ALREADY-active branch with is_active=True when at max quota STILL succeeds!
    updated_active = svc.update_branch(ctx, b1_id, {"is_active": True, "name": "HQ Renamed"})
    assert updated_active["name"] == "HQ Renamed"
    assert updated_active["is_active"] is True
    assert repo.count_active_calls == 0
    assert repo.get_branch_calls == 0


# ---------------------------------------------------------------------------
# 2. Workspace: Pure Service with Fake Repo + Fake Cache + Fake Cloud
# ---------------------------------------------------------------------------


class _FakeWorkspaceRepo:
    def __init__(self) -> None:
        self.config: dict[str, Any] = {
            "brand_name": "Pure Brand",
            "tagline": "Fast",
            "logo_url": None,
            "custom_pages": [],
            "translations": {},
            "version_lock": 1,
            "updated_at": datetime.now(UTC).isoformat(),
        }
        self.updated_payloads: list[dict[str, Any]] = []

    def get_config(
        self, ctx: CompanyContext, *, conn: TransactionHandle | None = None
    ) -> dict[str, Any]:
        _ = ctx, conn
        return dict(self.config)

    def get_ui_config(self, ctx: CompanyContext) -> dict[str, Any]:
        return self.get_config(ctx)

    def get_sitemap_data(self, ctx: CompanyContext) -> dict[str, Any]:
        return {"company_slug": ctx.slug, "product_skus": [], "blog_slugs": []}

    def update_config(
        self,
        ctx: CompanyContext,
        payload: dict[str, Any],
        actor_email: str = "system",
        actor_role: str = "",
    ) -> dict[str, Any]:
        _ = ctx, actor_email, actor_role
        self.updated_payloads.append(payload)
        self.config.update(payload)
        return dict(self.config)

    def update_logo_url(
        self, ctx: CompanyContext, logo_url: str, *, actor_email: str, actor_role: str = ""
    ) -> int:
        _ = ctx, actor_email, actor_role
        self.config["logo_url"] = logo_url
        self.config["version_lock"] = int(self.config["version_lock"]) + 1
        return int(self.config["version_lock"])

    def ensure_default_workspace_config(
        self,
        ctx: CompanyContext,
        *,
        brand_name: str,
        tagline: str = "",
        conn: TransactionHandle | None = None,
    ) -> dict[str, Any]:
        _ = ctx, conn
        self.config["brand_name"] = brand_name
        self.config["tagline"] = tagline
        return dict(self.config)


def test_workspace_pure_service_logo_cache_and_layout() -> None:
    ctx = _make_ctx()
    principal = _make_principal(ctx.slug)
    repo = _FakeWorkspaceRepo()
    cache = _FakeCacheService()
    settings = _FakeSettings()
    cloud = _FakeCloudServices()
    svc = WorkspaceApplicationService(repo, cache=cache, settings=settings)

    # Cached portal returns immediately without calling DB/other modules
    cache.set_json(
        "public_portal",
        f"{ctx.company_id}:en",
        {"cached": True, "cloud_provider": "old"},
        ttl_seconds=60,
    )
    portal = svc.get_public_portal(ctx, cloud_provider="fake", lang="en", apply_home_limits=True)
    assert portal == {"cached": True, "cloud_provider": "fake"}

    # Layout update rejects javascript: XSS URL via pure shared_kernel.domain.rules
    with pytest.raises(ValidationError, match="Unsafe URL scheme"):
        svc.update_layout(
            ctx,
            {"brand_name": "Evil", "logo_url": "javascript:alert(1)"},
            actor_email=principal.email,
            actor_role="company_owner",
        )

    # Valid logo upload + fetch round-trip via Fake CloudServicesPort
    png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
    uploaded = svc.upload_logo(ctx, principal, png_bytes, "logo.png", "image/png", cloud)
    assert uploaded["content_type"] == "image/png"
    assert uploaded["version_lock"] == 2
    fetched_bytes, fetched_ct = svc.get_logo(ctx, cloud)
    assert fetched_bytes == png_bytes
    assert fetched_ct == "image/png"

    # Malicious SVG rejected
    with pytest.raises(ValidationError, match="Unsafe SVG"):
        svc.upload_logo(
            ctx,
            principal,
            b"<svg><script>alert(1)</script></svg>",
            "xss.svg",
            "image/svg+xml",
            cloud,
        )


# ---------------------------------------------------------------------------
# 3. Kanban: Pure Service with Fake Repo + Fake NotificationHub
# ---------------------------------------------------------------------------


class _FakeKanbanRepo:
    def __init__(self, *, active_members: dict[UUID, dict[str, Any]] | None = None) -> None:
        self.members = active_members or {}
        self.tasks: dict[UUID, dict[str, Any]] = {}

    def count_tasks(self, ctx: CompanyContext, *, conn: TransactionHandle | None = None) -> int:
        _ = ctx, conn
        return len(self.tasks)

    def list_assignees(self, ctx: CompanyContext) -> list[dict[str, Any]]:
        _ = ctx
        return list(self.members.values())

    def get_active_member(self, ctx: CompanyContext, target_user_id: UUID) -> dict[str, Any] | None:
        _ = ctx
        return self.members.get(target_user_id)

    def get_board(
        self,
        ctx: CompanyContext,
        *,
        priority: str | None = None,
        assignee_user_id: UUID | None = None,
        branch_id: UUID | None = None,
        q: str | None = None,
    ) -> dict[str, Any]:
        _ = ctx, priority, assignee_user_id, branch_id, q
        return {"total": len(self.tasks)}

    def create_task(
        self,
        ctx: CompanyContext,
        *,
        actor_email: str,
        actor_role: str,
        title: str,
        description: str,
        status: str,
        priority: str,
        assignee_user_id: UUID | None,
        assignee_name: str,
        assignee_email: str,
        branch_id: UUID | None,
        due_date: str | None,
        tags: list[str],
    ) -> dict[str, Any]:
        _ = ctx, actor_role, description, priority, assignee_user_id, assignee_name
        _ = assignee_email, branch_id, due_date, tags
        tid = uuid4()
        task = {
            "id": str(tid),
            "task_number": "TSK-0001",
            "title": title,
            "status": status,
            "created_by_email": actor_email,
        }
        self.tasks[tid] = task
        return task

    def get_task(self, ctx: CompanyContext, task_id: UUID) -> dict[str, Any]:
        _ = ctx
        return self.tasks[task_id]

    def get_task_detail(self, ctx: CompanyContext, task_id: UUID) -> dict[str, Any]:
        _ = ctx
        return {"task": self.tasks[task_id], "comments": []}

    def update_task(
        self,
        ctx: CompanyContext,
        task_id: UUID,
        *,
        actor_email: str,
        actor_role: str,
        version_lock: int,
        title: str | None = None,
        description: str | None = None,
        status: str | None = None,
        priority: str | None = None,
        assignee_provided: bool = False,
        assignee_user_id: UUID | None = None,
        assignee_name: str = "",
        assignee_email: str = "",
        branch_provided: bool = False,
        branch_id: UUID | None = None,
        due_date_provided: bool = False,
        due_date: str | None = None,
        tags: list[str] | None = None,
        position: int | None = None,
    ) -> tuple[dict[str, Any], bool]:
        _ = ctx, actor_email, actor_role, version_lock, title, description, priority
        _ = assignee_provided, assignee_user_id, assignee_name, assignee_email
        _ = branch_provided, branch_id, due_date_provided, due_date, tags, position
        task = self.tasks[task_id]
        if status is not None and status != task["status"]:
            task["status"] = status
            return task, True
        return task, False

    def delete_task(
        self, ctx: CompanyContext, task_id: UUID, *, actor_email: str, actor_role: str
    ) -> dict[str, Any]:
        _ = ctx, actor_email, actor_role
        self.tasks.pop(task_id, None)
        return {"deleted": True, "id": str(task_id)}

    def add_comment(
        self, ctx: CompanyContext, task_id: UUID, *, principal: AuthPrincipal, body: str
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        _ = ctx, principal
        return self.tasks[task_id], {"id": str(uuid4()), "body": body}


def test_kanban_pure_service_notifications_and_delete_rule() -> None:
    ctx = _make_ctx()
    owner = _make_principal(ctx.slug, role=Role.COMPANY_OWNER, email="owner@pure-org.test")
    other_seller = _make_principal(ctx.slug, role=Role.SELLER, email="other@pure-org.test")
    hub = _FakeNotificationHub()
    repo = _FakeKanbanRepo()
    svc = TenantKanbanApplicationService(repo, notifications=hub)

    # Unknown assignee -> 404
    with pytest.raises(NotFoundError):
        svc.create_task(
            ctx,
            owner,
            title="Fix bug",
            description="",
            status="todo",
            priority="high",
            assignee_user_id=uuid4(),
            branch_id=None,
            due_date=None,
            tags=[],
        )

    created = svc.create_task(
        ctx,
        owner,
        title="Ship Wave 3",
        description="",
        status="todo",
        priority="high",
        assignee_user_id=None,
        branch_id=None,
        due_date=None,
        tags=["arch"],
    )
    assert hub.events[-1]["event_type"] == "kanban.task_created"

    # Non-creator seller cannot delete owner's task
    with pytest.raises(ForbiddenRoleError):
        svc.delete_task(ctx, other_seller, UUID(created["id"]))

    # Updating status publishes update event; no-op update does not
    svc.update_task(ctx, owner, UUID(created["id"]), version_lock=1, status="done")
    assert hub.events[-1]["event_type"] == "kanban.task_updated"
    count_before = len(hub.events)
    svc.update_task(ctx, owner, UUID(created["id"]), version_lock=2, status="done")
    assert len(hub.events) == count_before

    svc.add_comment(ctx, owner, UUID(created["id"]), body="Looks clean!")
    assert hub.events[-1]["event_type"] == "kanban.task_commented"


# ---------------------------------------------------------------------------
# 4. Messaging: Pure Service with Fake Repo + Fake NotificationHub
# ---------------------------------------------------------------------------


class _FakeMessagingRepo:
    def __init__(self, members: dict[UUID, dict[str, Any]]) -> None:
        self.members = members

    def count_messages(self, ctx: CompanyContext, *, conn: TransactionHandle | None = None) -> int:
        _ = ctx, conn
        return 0

    def list_contacts(self, ctx: CompanyContext, *, current_user_id: UUID) -> list[dict[str, Any]]:
        _ = ctx, current_user_id
        return list(self.members.values())

    def get_active_member(self, ctx: CompanyContext, target_user_id: UUID) -> dict[str, Any] | None:
        _ = ctx
        return self.members.get(target_user_id)

    def list_messages(
        self, ctx: CompanyContext, *, room_key: str, page: int = 1, page_size: int = 50
    ) -> tuple[list[dict[str, Any]], int]:
        _ = ctx, room_key, page, page_size
        return [], 0

    def create_message(
        self,
        ctx: CompanyContext,
        *,
        principal: AuthPrincipal,
        room_key: str,
        recipient_user_id: UUID | None,
        body: str,
    ) -> dict[str, Any]:
        _ = ctx
        return {
            "id": str(uuid4()),
            "room_key": room_key,
            "sender_user_id": str(principal.user_id),
            "sender_email": principal.email,
            "recipient_user_id": str(recipient_user_id) if recipient_user_id else None,
            "body": body,
        }

    def list_support_tickets(
        self,
        ctx: CompanyContext,
        *,
        status: str | None = None,
        priority: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        _ = ctx, status, priority, page, page_size
        return [], 0

    def create_support_ticket(
        self,
        ctx: CompanyContext,
        *,
        principal: AuthPrincipal,
        subject: str,
        description: str,
        category: str,
        priority: str,
        module_code: str,
    ) -> dict[str, Any]:
        _ = ctx, principal, description
        return {
            "id": str(uuid4()),
            "ticket_number": "SUP-001",
            "subject": subject,
            "category": category,
            "priority": priority,
            "module_code": module_code,
            "status": "new",
        }

    def get_support_ticket_detail(self, ctx: CompanyContext, ticket_id: UUID) -> dict[str, Any]:
        _ = ctx
        return {"id": str(ticket_id)}

    def append_tenant_ticket_message(
        self, ctx: CompanyContext, ticket_id: UUID, *, principal: AuthPrincipal, body: str
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        _ = ctx, principal
        return (
            {"id": str(ticket_id), "ticket_number": "SUP-001"},
            {"id": str(uuid4()), "body": body},
        )


def test_messaging_pure_service_dm_targeting_and_support_notifications(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _make_ctx()
    sender = _make_principal(ctx.slug)
    peer_id = uuid4()
    repo = _FakeMessagingRepo({peer_id: {"user_id": str(peer_id), "email": "peer@pure-org.test"}})
    hub = _FakeNotificationHub()
    svc = TenantMessagingApplicationService(repo, notifications=hub)

    audit_calls: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "app.organization.messaging.application.service.record_audit_event",
        lambda *a, **kw: audit_calls.append(kw),
    )

    # DM targets ONLY sender + recipient (never leaks body in notification message)
    svc.send_message(ctx, sender, room_key="dm:1", recipient_user_id=peer_id, body="secret payload")
    dm_ev = hub.events[-1]
    assert set(dm_ev["target_user_ids"]) == {str(sender.user_id), str(peer_id)}
    assert "secret payload" not in dm_ev["message"]

    # Unknown recipient -> NotFoundError
    with pytest.raises(NotFoundError):
        svc.send_message(ctx, sender, room_key="dm:2", recipient_user_id=uuid4(), body="hi")

    # Support ticket notifies platform channel + records audit event
    ticket = svc.create_support_ticket(
        ctx,
        sender,
        subject="Need help",
        description="Details",
        category="bug",
        priority="high",
        module_code="commerce",
    )
    assert ticket["ticket_number"] == "SUP-001"
    assert hub.events[-1]["channel"] == "platform"
    assert hub.events[-1]["event_type"] == "support.ticket_created"
    assert len(audit_calls) == 1


# ---------------------------------------------------------------------------
# 5. Maintenance: Pure Domain Rules + Fake Repository
# ---------------------------------------------------------------------------


class _FakeMaintenanceRepo:
    def __init__(self, *, active_grant: dict[str, Any] | None = None) -> None:
        self.active_grant = active_grant
        self.created_requests: list[dict[str, Any]] = []

    def list_technicians(self, ctx: CompanyContext) -> list[dict[str, Any]]:
        _ = ctx
        return []

    def create_technician(
        self,
        ctx: CompanyContext,
        *,
        email: str,
        full_name: str,
        password: str,
        ttl_days: int = DEFAULT_TECH_TTL_DAYS,
        notes: str = "",
    ) -> dict[str, Any]:
        _ = ctx, full_name, password, notes
        return {
            "user_id": str(uuid4()),
            "email": email,
            "expires_at": (datetime.now(UTC) + timedelta(days=ttl_days)).isoformat(),
        }

    def update_technician_expiry(
        self, ctx: CompanyContext, target_user_id: UUID, ttl_days: int
    ) -> dict[str, Any]:
        _ = ctx
        return {
            "user_id": str(target_user_id),
            "is_expired": False,
            "is_revoked": False,
            "expires_at": (datetime.now(UTC) + timedelta(days=ttl_days)).isoformat(),
        }

    def revoke_technician(self, ctx: CompanyContext, target_user_id: UUID) -> dict[str, Any]:
        _ = ctx
        return {"user_id": str(target_user_id), "email": "tech@pure-org.test"}

    def count_pending_requests(
        self, ctx: CompanyContext, *, conn: TransactionHandle | None = None
    ) -> int:
        _ = ctx, conn
        return len(self.created_requests)

    def list_requests(
        self,
        ctx: CompanyContext,
        *,
        technician_user_id: UUID | None = None,
        status: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        _ = ctx, technician_user_id, status, page, page_size
        return list(self.created_requests), len(self.created_requests)

    def create_access_request(
        self,
        ctx: CompanyContext,
        *,
        principal: AuthPrincipal,
        module_code: str,
        reason: str,
        requested_duration_hours: int = 24,
    ) -> dict[str, Any]:
        _ = ctx, principal, reason
        rec = {
            "id": str(uuid4()),
            "module_code": module_code,
            "requested_duration_hours": requested_duration_hours,
        }
        self.created_requests.append(rec)
        return rec

    def review_access_request(
        self,
        ctx: CompanyContext,
        request_id: UUID,
        *,
        approve: bool,
        reviewer_email: str,
        duration_hours: int | None = None,
        review_note: str = "",
    ) -> dict[str, Any]:
        _ = ctx, approve, reviewer_email, duration_hours
        return {
            "id": str(request_id),
            "module_code": "commerce",
            "technician_email": "tech@pure-org.test",
            "expires_at": (datetime.now(UTC) + timedelta(hours=12)).isoformat(),
            "review_note": review_note,
        }

    def revoke_access_request(
        self,
        ctx: CompanyContext,
        request_id: UUID,
        *,
        reviewer_email: str,
        review_note: str = "",
    ) -> dict[str, Any]:
        _ = ctx, reviewer_email, review_note
        return {
            "id": str(request_id),
            "module_code": "commerce",
            "technician_email": "tech@pure-org.test",
        }

    def has_active_grant(
        self,
        ctx: CompanyContext,
        technician_user_id: UUID,
        module_code: str,
        *,
        conn: TransactionHandle | None = None,
    ) -> dict[str, Any] | None:
        _ = ctx, technician_user_id, module_code, conn
        return self.active_grant

    def read_module_trace_data(
        self, ctx: CompanyContext, module_code: str, limit: int = 50
    ) -> dict[str, Any]:
        _ = limit
        return {
            "company_slug": ctx.slug,
            "module_code": module_code,
            "read_only_transaction": True,
            "tables": [{"table_name": "orders", "row_count": 1}],
        }

    def read_module_trace_logs(
        self,
        ctx: CompanyContext,
        module_code: str,
        limit: int = 50,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        _ = limit, request_id
        return {
            "company_slug": ctx.slug,
            "module_code": module_code,
            "read_only_transaction": True,
            "audit_logs": [],
            "outbox_events": [],
        }


def test_maintenance_domain_rules_and_pure_service(monkeypatch: pytest.MonkeyPatch) -> None:
    assert validate_maintenance_ttl_days(1) == 1
    assert validate_maintenance_ttl_days(MAX_TECH_TTL_DAYS) == MAX_TECH_TTL_DAYS
    assert validate_maintenance_ttl_hours(24) == 24
    assert validate_maintenance_ttl_hours(MAX_MAINTENANCE_TTL_HOURS) == MAX_MAINTENANCE_TTL_HOURS
    assert validate_readonly_module_scope("  Commerce ") == "commerce"

    for bad_days in [True, False, 0, -1, MAX_TECH_TTL_DAYS + 1]:
        with pytest.raises(ValidationError):
            validate_maintenance_ttl_days(bad_days)

    for bad_hours in [True, False, 0, -5, MAX_MAINTENANCE_TTL_HOURS + 1]:
        with pytest.raises(ValidationError):
            validate_maintenance_ttl_hours(bad_hours)

    with pytest.raises(ValidationError):
        validate_readonly_module_scope("billing_internal")

    monkeypatch.setattr(
        "app.organization.maintenance.application.service.record_audit_event",
        lambda *a, **kw: {},
    )

    ctx = _make_ctx()
    owner = _make_principal(ctx.slug, role=Role.COMPANY_OWNER)
    tech = _make_principal(ctx.slug, role=Role.MAINTENANCE_TECH, email="tech@pure-org.test")
    hub = _FakeNotificationHub()
    repo = _FakeMaintenanceRepo(active_grant=None)
    svc = MaintenanceApplicationService(repo, notifications=hub)

    # Strict bool/bounds rejected in application service BEFORE repo call
    with pytest.raises(ValidationError):
        svc.create_technician(
            ctx, owner, email="t@pure.test", full_name="T", password="pw", ttl_days=True
        )
    with pytest.raises(ValidationError):
        svc.create_access_request(
            ctx, tech, module_code="invalid_mod", reason="debug", requested_duration_hours=4
        )
    with pytest.raises(ValidationError):
        svc.create_access_request(
            ctx, tech, module_code="commerce", reason="debug", requested_duration_hours=9999
        )
    for bad_approve_hours in [0, -2, True, MAX_MAINTENANCE_TTL_HOURS + 1]:
        with pytest.raises(ValidationError):
            svc.approve_access_request(ctx, owner, uuid4(), duration_hours=bad_approve_hours)

    # Revoke technician evicts active WS connections
    tech_uid = uuid4()
    svc.revoke_technician(ctx, owner, tech_uid)
    assert str(tech_uid) in hub.evicted_users

    # Trace denied for temp tech without active grant
    with pytest.raises(AuthorizationError):
        svc.trace_module_data(ctx, tech, "commerce")

    # Trace allowed when active grant exists, with grant_expires_at attached
    repo.active_grant = {"id": str(uuid4()), "expires_at": "2099-01-01T00:00:00+00:00"}
    data = svc.trace_module_data(ctx, tech, "Commerce")
    assert data["module_code"] == "commerce"
    assert data["grant_expires_at"] == "2099-01-01T00:00:00+00:00"


# ---------------------------------------------------------------------------
# 6. Audit + Outbox Relay CLI Architecture & Pure Services
# ---------------------------------------------------------------------------


class _FakeAuditRepo:
    def record_event(
        self,
        ctx: CompanyContext,
        actor_email: str,
        actor_role: str,
        action: str,
        resource_type: str,
        resource_id: str,
        metadata: dict[str, Any] | None = None,
        branch_id: UUID | None = None,
        request_id: str | None = None,
        conn: TransactionHandle | None = None,
    ) -> dict[str, Any]:
        _ = ctx, actor_email, actor_role, action, resource_type, resource_id
        _ = metadata, branch_id, request_id, conn
        return {"id": str(uuid4())}

    def list_logs_paginated(
        self,
        ctx: CompanyContext,
        branch_id: str | None = None,
        q: str | None = None,
        action: str | None = None,
        request_id: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        _ = ctx, branch_id, q, action, request_id, page, page_size
        return [], 0

    def list_recent_logs(
        self,
        ctx: CompanyContext,
        *,
        limit: int = 50,
        branch_id: UUID | str | None = None,
        action: str | None = None,
        action_prefixes: Sequence[str] | None = None,
        request_id: str | None = None,
        conn: TransactionHandle | None = None,
    ) -> list[dict[str, Any]]:
        _ = ctx, limit, branch_id, action, action_prefixes, request_id, conn
        return []

    def list_logs_by_request_id(
        self,
        ctx: CompanyContext,
        request_id: str,
        *,
        limit: int = 200,
        conn: TransactionHandle | None = None,
    ) -> list[dict[str, Any]]:
        _ = ctx, limit, conn
        return [{"id": "log-1", "request_id": request_id}]

    def count_logs(self, ctx: CompanyContext, *, conn: TransactionHandle | None = None) -> int:
        _ = ctx, conn
        return 1


class _FakeOutboxRepo:
    def __init__(self, *, fail_slugs: set[str] | None = None) -> None:
        self.fail_slugs = fail_slugs or set()
        self.pending = [{"id": str(uuid4()), "request_id": "req-1"}]

    def enqueue_event(
        self,
        ctx: CompanyContext,
        aggregate_type: str,
        aggregate_id: str,
        event_type: str,
        payload: dict[str, Any],
        max_attempts: int = 3,
        request_id: str | None = None,
        conn: TransactionHandle | None = None,
    ) -> dict[str, Any]:
        _ = ctx, aggregate_type, aggregate_id, event_type, payload, max_attempts, request_id, conn
        return {"id": str(uuid4())}

    def list_events_paginated(
        self,
        ctx: CompanyContext,
        status: str | None = None,
        request_id: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        _ = ctx, status, request_id, page, page_size
        return list(self.pending), len(self.pending)

    def list_recent_events(
        self,
        ctx: CompanyContext,
        *,
        limit: int = 50,
        status: str | None = None,
        aggregate_types: Sequence[str] | None = None,
        request_id: str | None = None,
        conn: TransactionHandle | None = None,
    ) -> list[dict[str, Any]]:
        _ = ctx, limit, status, aggregate_types, request_id, conn
        return []

    def list_outbox_by_request_id(
        self,
        ctx: CompanyContext,
        request_id: str,
        *,
        limit: int = 200,
        conn: TransactionHandle | None = None,
    ) -> list[dict[str, Any]]:
        _ = ctx, limit, conn
        return [{"id": "ob-1", "request_id": request_id}]

    def relay_pending_events(
        self,
        ctx: CompanyContext,
        mail: MailPort,
        max_batch: int = 50,
        retry_backoff_seconds: int = 0,
        target_event_id: str | None = None,
    ) -> dict[str, int]:
        _ = mail, max_batch, retry_backoff_seconds, target_event_id
        if ctx.slug in self.fail_slugs:
            raise RuntimeError(f"DB hiccup for {ctx.slug}")
        return {"relayed_count": 2, "failed_count": 0, "dead_lettered_count": 0}


class _FakePrincipalRepo:
    def __init__(self, principals: dict[UUID, AuthPrincipal]) -> None:
        self._principals = principals

    def load_principal(self, user_id: UUID) -> AuthPrincipal | None:
        return self._principals.get(user_id)


class _FakeOutboxQueueMetrics:
    def __init__(self) -> None:
        self.enqueued: list[tuple[str, str | None, str | None]] = []

    def enqueue(
        self,
        company_slug: str,
        event_id: str | None = None,
        *,
        request_id: str | None = None,
    ) -> str:
        self.enqueued.append((company_slug, event_id, request_id))
        return "q-1"

    def dispatch_if_enabled(
        self,
        company_slug: str,
        event_id: str | None = None,
        *,
        request_id: str | None = None,
    ) -> str | None:
        return self.enqueue(company_slug, event_id, request_id=request_id)

    def get_metrics(self, include_company_details: bool = False) -> dict[str, Any]:
        _ = include_company_details
        return {"queued": len(self.enqueued)}


def test_audit_and_outbox_relay_pure_services(monkeypatch: pytest.MonkeyPatch) -> None:
    _ = audit_app_pkg
    ctx = _make_ctx(slug="alpha-co")
    tenant_user = _make_principal("alpha-co", role=Role.COMPANY_OWNER)
    platform_user = _make_principal(is_platform_admin=True, email="super@platform.test")

    tokens = _FakeTokenService({"t-tenant": tenant_user, "t-plat": platform_user})
    principals = _FakePrincipalRepo(
        {tenant_user.user_id: tenant_user, platform_user.user_id: platform_user}
    )
    queue = _FakeOutboxQueueMetrics()
    hub = _FakeNotificationHub()
    outbox_repo = _FakeOutboxRepo(fail_slugs={"broken-co"})
    svc = AuditApplicationService(
        _FakeAuditRepo(),
        outbox_repo,
        tokens=tokens,
        principals=principals,
        outbox_queue=queue,
        notifications=hub,
    )

    monkeypatch.setattr(
        "app.organization.audit.application.service.get_company_by_slug",
        lambda slug: ctx if slug == "alpha-co" else None,
    )
    monkeypatch.setattr(
        "app.organization.audit.application.service.async_jobs_public.list_jobs_by_request_id",
        lambda _ctx, _rid: [],
    )
    monkeypatch.setattr(
        "app.organization.audit.application.service.payments_public.list_ledger_by_request_id",
        lambda _ctx, _rid: [],
    )

    assert svc.authenticate_tenant_ws("t-tenant", "alpha-co") == tenant_user
    with pytest.raises(AuthenticationError):
        svc.authenticate_tenant_ws("", "alpha-co")
    with pytest.raises(AuthorizationError):
        svc.authenticate_tenant_ws("t-plat", "alpha-co")

    with pytest.raises(ValidationError, match="Invalid request_id"):
        svc.get_request_trace(ctx, "bad;req")
    trace = svc.get_request_trace(ctx, "req_valid-01")
    assert trace["counts"]["audit_logs"] == 1
    assert trace["counts"]["outbox_events"] == 1

    dispatched = svc.dispatch_pending_outbox_events(ctx)
    assert dispatched["dispatched_count"] == 1
    assert len(queue.enqueued) == 1

    # Pure OutboxRelayApplicationService cycle across 2 companies (1 ok, 1 failing)
    broken_ctx = _make_ctx(slug="broken-co")
    req_ctx = _FakeRequestContext()
    relay_svc = OutboxRelayApplicationService(
        outbox_repo, mail=_FakeMailPort(), request_ctx=req_ctx
    )
    summary = relay_svc.run_cycle(
        companies=[{"slug": "alpha-co"}, {"slug": "broken-co"}],
        company_resolver=lambda s: ctx if s == "alpha-co" else broken_ctx,
    )
    assert summary["companies_processed"] == 2
    assert summary["totals"]["relayed_count"] == 2
    assert "broken-co" in summary["errors"]
    assert "alpha-co" in req_ctx.bound_slugs

    # CLI entrypoint delegates cleanly via wiring.build_outbox_relay_service
    cli_calls: list[dict[str, Any]] = []

    class _StubRelayService:
        def run_cycle(self, *, max_batch: int, retry_backoff_seconds: int) -> dict[str, Any]:
            cli_calls.append(
                {"max_batch": max_batch, "retry_backoff_seconds": retry_backoff_seconds}
            )
            return {"companies_processed": 1, "totals": {"relayed_count": 3}, "errors": {}}

    custom_mail = _FakeMailPort()
    wired_mails: list[MailPort | None] = []

    def _fake_builder(*, mail: MailPort | None = None) -> _StubRelayService:
        wired_mails.append(mail)
        return _StubRelayService()

    monkeypatch.setattr(outbox_worker_cli, "build_outbox_relay_service", _fake_builder)
    cli_res = outbox_worker_cli.run_outbox_relay_cycle(
        mail=custom_mail, max_batch=25, retry_backoff_seconds=15
    )
    assert cli_res["totals"]["relayed_count"] == 3
    assert wired_mails == [custom_mail]
    assert cli_calls == [{"max_batch": 25, "retry_backoff_seconds": 15}]


# ---------------------------------------------------------------------------
# 7. Identity: Pure Domain Rules + Fake Repository
# ---------------------------------------------------------------------------


class _FakeIdentityRepo:
    def __init__(self, *, auth_user: dict[str, Any] | None = None) -> None:
        self.auth_user = auth_user
        self.audit_outbox_calls: list[dict[str, Any]] = []

    def load_principal_by_user_id(
        self, user_id: UUID, *, conn: TransactionHandle | None = None
    ) -> AuthPrincipal | None:
        _ = user_id, conn
        return None

    def authenticate(self, email: str, password: str) -> dict[str, Any]:
        _ = email, password
        if self.auth_user is None:
            raise AuthenticationError("Invalid email or password")
        return {"access_token": "tok", "token_type": "bearer", "user": self.auth_user}

    def change_password(
        self, user_id: UUID, current_password: str, new_password: str
    ) -> dict[str, str]:
        _ = user_id, current_password, new_password
        return {"status": "password_updated"}

    def get_team_member(self, ctx: CompanyContext, user_id: UUID) -> dict[str, Any]:
        _ = ctx
        return {"user_id": str(user_id)}

    def list_team(self, ctx: CompanyContext) -> list[dict[str, Any]]:
        _ = ctx
        return []

    def list_team_paginated(
        self,
        ctx: CompanyContext,
        *,
        q: str | None = None,
        role: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        _ = ctx, q, role, page, page_size
        return [], 0

    def invite_member(
        self,
        ctx: CompanyContext,
        *,
        email: str,
        full_name: str,
        password: str,
        role: str,
        branch_id: str | None = None,
    ) -> dict[str, Any]:
        _ = ctx, password
        return {
            "user_id": str(uuid4()),
            "email": email,
            "full_name": full_name,
            "role": role,
            "branch_id": branch_id,
            "branch_name": "HQ" if branch_id else None,
        }

    def record_invite_audit_and_outbox(
        self,
        ctx: CompanyContext,
        *,
        actor_email: str,
        actor_role: str,
        member: dict[str, Any],
        subject: str,
        body_text: str,
    ) -> None:
        _ = ctx
        self.audit_outbox_calls.append(
            {
                "actor_email": actor_email,
                "actor_role": actor_role,
                "member": member,
                "subject": subject,
                "body_text": body_text,
            }
        )

    def update_member(
        self,
        ctx: CompanyContext,
        actor_user_id: UUID,
        target_user_id: UUID,
        *,
        role: str | None = None,
        branch_id: str | None = None,
        clear_branch_scope: bool = False,
    ) -> dict[str, Any]:
        _ = ctx, actor_user_id, clear_branch_scope
        return {
            "user_id": str(target_user_id),
            "email": "u@pure-org.test",
            "role": role or "seller",
            "branch_id": branch_id,
        }

    def remove_member(self, ctx: CompanyContext, actor_user_id: UUID, target_user_id: UUID) -> None:
        _ = ctx, actor_user_id, target_user_id

    def get_user_by_id(
        self, user_id: UUID, *, conn: TransactionHandle | None = None
    ) -> dict[str, Any] | None:
        _ = user_id, conn
        return None

    def get_users_by_ids(
        self, user_ids: Sequence[UUID], *, conn: TransactionHandle | None = None
    ) -> dict[UUID, dict[str, Any]]:
        _ = user_ids, conn
        return {}

    def get_user_by_email(
        self, email: str, *, conn: TransactionHandle | None = None
    ) -> dict[str, Any] | None:
        _ = email, conn
        return None

    def list_company_members_brief(
        self, company_id: UUID, *, conn: TransactionHandle | None = None
    ) -> list[dict[str, Any]]:
        _ = company_id, conn
        return []

    def upsert_temp_maintenance_membership(
        self,
        company_id: UUID,
        *,
        email: str,
        full_name: str,
        password_hash: str,
        expires_at: datetime,
        notes: str = "",
        conn: TransactionHandle | None = None,
    ) -> dict[str, Any]:
        _ = company_id, email, full_name, password_hash, expires_at, notes, conn
        return {}

    def revoke_temp_maintenance_membership(
        self, company_id: UUID, user_id: UUID, *, conn: TransactionHandle | None = None
    ) -> dict[str, Any] | None:
        _ = company_id, user_id, conn
        return None

    def list_temp_maintenance_memberships(
        self, company_id: UUID, *, conn: TransactionHandle | None = None
    ) -> list[dict[str, Any]]:
        _ = company_id, conn
        return []

    def list_active_company_members(
        self,
        company_id: UUID,
        *,
        exclude_temp_maintenance: bool = False,
        conn: TransactionHandle | None = None,
    ) -> list[dict[str, Any]]:
        _ = company_id, exclude_temp_maintenance, conn
        return []

    def get_active_company_member(
        self,
        company_id: UUID,
        user_id: UUID,
        *,
        exclude_temp_maintenance: bool = False,
        conn: TransactionHandle | None = None,
    ) -> dict[str, Any] | None:
        _ = company_id, user_id, exclude_temp_maintenance, conn
        return None

    def update_temp_maintenance_expiry(
        self,
        company_id: UUID,
        user_id: UUID,
        *,
        expires_at: datetime,
        conn: TransactionHandle | None = None,
    ) -> dict[str, Any] | None:
        _ = company_id, user_id, expires_at, conn
        return None

    def get_company_membership(
        self, company_id: UUID, user_id: UUID, *, conn: TransactionHandle | None = None
    ) -> dict[str, Any] | None:
        _ = company_id, user_id, conn
        return None

    def list_platform_admins(
        self, *, conn: TransactionHandle | None = None
    ) -> list[dict[str, Any]]:
        _ = conn
        return []


def test_identity_domain_rules_and_pure_service() -> None:
    assert validate_login_realm("  TENANT ") == "tenant"
    with pytest.raises(ValidationError):
        validate_login_realm("invalid-realm")

    tenant_user = {"is_platform_admin": False, "memberships": {"pure-org": {"role": "seller"}}}
    with pytest.raises(AuthorizationError):
        assert_login_realm_allowed(tenant_user, norm_realm="platform", norm_company_slug=None)
    with pytest.raises(AuthorizationError):
        assert_login_realm_allowed(tenant_user, norm_realm="tenant", norm_company_slug="other-org")

    principal = _make_principal("pure-org")
    serialized = serialize_principal(principal)
    assert serialized["email"] == principal.email
    assert "pure-org" in serialized["memberships"]

    # Rate-limited login -> RateLimitError
    hub = _FakeNotificationHub()
    repo = _FakeIdentityRepo(auth_user=tenant_user)
    blocked_svc = IdentityApplicationService(
        repo,
        rate_limiter=_FakeRateLimiter(allow=False, retry_after=15),
        settings=_FakeSettings(),
        notifications=hub,
    )
    with pytest.raises(RateLimitError):
        blocked_svc.login("owner@pure-org.test", "secret")

    # Platform admin rejected from tenant login
    platform_repo = _FakeIdentityRepo(auth_user={"is_platform_admin": True, "memberships": {}})
    platform_svc = IdentityApplicationService(
        platform_repo,
        rate_limiter=_FakeRateLimiter(allow=True),
        settings=_FakeSettings(),
        notifications=hub,
    )
    with pytest.raises(AuthorizationError, match="Platform accounts cannot sign in to tenant"):
        platform_svc.login(
            "super@platform.test", "secret", auth_realm="tenant", company_slug="pure-org"
        )

    # Allowed login + invite emits audit/outbox + WS notification
    ok_svc = IdentityApplicationService(
        repo,
        rate_limiter=_FakeRateLimiter(allow=True),
        settings=_FakeSettings(),
        notifications=hub,
    )
    res = ok_svc.login(
        "owner@pure-org.test", "secret", auth_realm="tenant", company_slug="pure-org"
    )
    assert res["token_type"] == "bearer"
    ctx = _make_ctx(slug="pure-org")
    invited = ok_svc.invite_member(
        ctx,
        principal,
        email="new@pure-org.test",
        full_name="New Staff",
        password="pw",
        role="seller",
    )
    assert invited["email"] == "new@pure-org.test"
    assert len(repo.audit_outbox_calls) == 1
    assert hub.events[-1]["event_type"] == "team.invited"


# ---------------------------------------------------------------------------
# 8. Customer Portal: Pure OTP Rules + Fake Repository
# ---------------------------------------------------------------------------


class _FakeCustomerPortalRepo:
    def __init__(self) -> None:
        self.challenges: dict[tuple[UUID, str], str] = {}

    def store_otp_challenge(self, ctx: CompanyContext, norm_email: str, code_hash: str) -> None:
        self.challenges[(ctx.company_id, norm_email)] = code_hash

    def consume_otp_challenge(
        self,
        ctx: CompanyContext,
        norm_email: str,
        code_hash: str,
        *,
        max_failed_attempts: int = 5,
    ) -> bool:
        _ = max_failed_attempts
        key = (ctx.company_id, norm_email)
        if self.challenges.get(key) == code_hash:
            del self.challenges[key]
            return True
        return False

    def count_active_otp_challenges(
        self, ctx: CompanyContext, *, conn: TransactionHandle | None = None
    ) -> int:
        _ = ctx, conn
        return len(self.challenges)

    def list_orders(self, ctx: CompanyContext, customer_email: str) -> list[dict[str, Any]]:
        _ = ctx, customer_email
        return []

    def list_orders_paginated(
        self,
        ctx: CompanyContext,
        customer_email: str,
        *,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        _ = ctx, customer_email, page, page_size
        return [], 0

    def list_lookups(self, ctx: CompanyContext, customer_email: str) -> list[dict[str, Any]]:
        _ = ctx, customer_email
        return []

    def list_lookups_paginated(
        self,
        ctx: CompanyContext,
        customer_email: str,
        *,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        _ = ctx, customer_email, page, page_size
        return [], 0


def test_customer_portal_domain_rules_and_pure_otp_flow() -> None:
    assert normalize_customer_portal_email("  Buyer@Example.TEST ") == "buyer@example.test"
    with pytest.raises(ValidationError):
        normalize_customer_portal_email("not-an-email")

    assert validate_otp_max_failed_attempts(5) == 5
    for bad in [True, False, 0, -2]:
        with pytest.raises(ValidationError):
            validate_otp_max_failed_attempts(bad)

    ctx = _make_ctx(slug="shop-co")
    h1 = hash_customer_otp(ctx.company_id, "buyer@example.test", "123456")
    h2 = hash_customer_otp(ctx.company_id, "buyer@example.test", "123456")
    assert h1 == h2 and len(h1) == 64

    repo = _FakeCustomerPortalRepo()
    mail = _FakeMailPort()
    svc = CustomerPortalApplicationService(
        repo,
        mail=mail,
        rate_limiter=_FakeRateLimiter(allow=True),
        tokens=_FakeTokenService(),
        settings=_FakeSettings(allow_sandbox_otp_hint=True),
    )

    req_res = svc.request_code(ctx, "  Buyer@Example.TEST ")
    assert req_res["status"] == "sent"
    assert req_res["email"] == "buyer@example.test"
    code = req_res["sandbox_otp_hint"]
    assert len(mail.sent) == 1

    # Wrong code fails
    with pytest.raises(AuthenticationError):
        svc.verify_code(ctx, "buyer@example.test", "000000")

    # Right code issues portal token and consumes challenge (single-use)
    verified = svc.verify_code(ctx, "buyer@example.test", code)
    assert verified["customer_token"] == "portal:shop-co:buyer@example.test"
    with pytest.raises(AuthenticationError):
        svc.verify_code(ctx, "buyer@example.test", code)


# ---------------------------------------------------------------------------
# 9. Isolation: Pure Service with Fake Repository
# ---------------------------------------------------------------------------


class _FakeIsolationRepo:
    def check_db_ready(self) -> bool:
        return True

    def get_db_pool_metrics(self) -> dict[str, Any]:
        return {"app_read": {"replica_enabled": False}, "owner_read": {"replica_enabled": False}}

    def get_redis_status(self) -> dict[str, Any]:
        return {"configured": False, "connected": False}

    def get_dashboard_stats(self, ctx: CompanyContext) -> dict[str, Any]:
        _ = ctx
        return {"branch_count": 2, "order_count": 5}

    def run_isolation_proof(self, ctx: CompanyContext) -> dict[str, Any]:
        return {"schema_name": ctx.schema_name, "passed": True}


def test_isolation_pure_service_health_and_dashboard(monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = _make_ctx(slug="iso-co")
    principal = _make_principal("iso-co")
    svc = IsolationApplicationService(_FakeIsolationRepo(), settings=_FakeSettings())

    health = svc.get_health("fake")
    assert health == {
        "status": "ok",
        "cloud_provider": "fake",
        "mailpit_ui_url": "http://localhost:8025",
    }
    assert svc.check_readiness() is True
    assert svc.get_isolation_proof(ctx)["passed"] is True

    monkeypatch.setattr(
        "app.organization.isolation.application.service.list_company_billing",
        lambda _cid: {
            "current_month_estimated_fee_cents": 150,
            "current_billing_month": "2026-04",
            "next_settlement_date": "2026-05-01",
            "invoices": [{"status": "issued"}, {"status": "paid"}],
        },
    )
    monkeypatch.setattr(
        "app.organization.isolation.application.service.get_company_subscription_details",
        lambda _cid: {"module_discount_pct": 10},
    )
    monkeypatch.setattr(
        "app.organization.isolation.application.service.list_retention_notices",
        lambda _cid: [],
    )
    monkeypatch.setattr(
        "app.organization.isolation.application.service.list_branches",
        lambda _ctx: [{"id": "b1", "name": "HQ"}],
    )
    monkeypatch.setattr(
        "app.organization.isolation.application.service.get_workspace_config",
        lambda _ctx: {"brand_name": "Iso Brand"},
    )

    dash = svc.get_admin_dashboard(ctx, principal, _FakeCloudServices(fail_secrets=True))
    assert dash["billing_summary"]["unpaid_invoices"] == 1
    assert dash["cloud"]["secret_metadata"]["status"] == "unreachable"
    assert dash["metrics"]["current_month_commission_1pct_cents"] == 150


# ---------------------------------------------------------------------------
# 10. Fail-Closed TransactionHandle Narrowing (Zero DB)
# ---------------------------------------------------------------------------


def test_organization_repositories_reject_bogus_transaction_handle_fail_closed() -> None:
    ctx = _make_ctx()
    bogus: Any = SimpleNamespace(info={})
    uid = uuid4()

    branch_repo = SqlAlchemyBranchRepository()
    with pytest.raises(TypeError, match="Expected SQLAlchemy Connection"):
        branch_repo.get_branch_by_id(ctx, uid, conn=bogus)
    # Must fail-closed EVEN BEFORE early-return guards (empty ids / blank search)
    with pytest.raises(TypeError, match="Expected SQLAlchemy Connection"):
        branch_repo.get_branches_by_ids(ctx, [], conn=bogus)
    with pytest.raises(TypeError, match="Expected SQLAlchemy Connection"):
        branch_repo.search_branch_ids(ctx, q="", conn=bogus)
    with pytest.raises(TypeError, match="Expected SQLAlchemy Connection"):
        branch_repo.count_active_branches(ctx, conn=bogus)

    ws_repo = SqlAlchemyWorkspaceRepository()
    with pytest.raises(TypeError, match="Expected SQLAlchemy Connection"):
        ws_repo.get_config(ctx, conn=bogus)

    kanban_repo = SqlAlchemyTenantKanbanRepository()
    with pytest.raises(TypeError, match="Expected SQLAlchemy Connection"):
        kanban_repo.count_tasks(ctx, conn=bogus)

    msg_repo = SqlAlchemyTenantMessagingRepository()
    with pytest.raises(TypeError, match="Expected SQLAlchemy Connection"):
        msg_repo.count_messages(ctx, conn=bogus)

    maint_repo = SqlAlchemyMaintenanceRepository()
    with pytest.raises(TypeError, match="Expected SQLAlchemy Connection"):
        maint_repo.count_pending_requests(ctx, conn=bogus)
    with pytest.raises(TypeError, match="Expected SQLAlchemy Connection"):
        maint_repo.has_active_grant(ctx, uid, "commerce", conn=bogus)

    audit_repo = SqlAlchemyAuditRepository()
    with pytest.raises(TypeError, match="Expected SQLAlchemy Connection"):
        audit_repo.list_logs_by_request_id(ctx, "", conn=bogus)
    with pytest.raises(TypeError, match="Expected SQLAlchemy Connection"):
        audit_repo.count_logs(ctx, conn=bogus)

    outbox_repo = SqlAlchemyOutboxRepository()
    with pytest.raises(TypeError, match="Expected SQLAlchemy Connection"):
        outbox_repo.list_outbox_by_request_id(ctx, "", conn=bogus)

    identity_repo = SqlAlchemyIdentityRepository()
    with pytest.raises(TypeError, match="Expected SQLAlchemy Connection"):
        identity_repo.get_users_by_ids([], conn=bogus)
    with pytest.raises(TypeError, match="Expected SQLAlchemy Connection"):
        identity_repo.load_principal_by_user_id(uid, conn=bogus)

    cp_repo = SqlAlchemyCustomerPortalRepository()
    with pytest.raises(TypeError, match="Expected SQLAlchemy Connection"):
        cp_repo.count_active_otp_challenges(ctx, conn=bogus)
