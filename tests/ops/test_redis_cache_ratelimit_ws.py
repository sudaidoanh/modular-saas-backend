from __future__ import annotations

import asyncio
import json
import os
import time
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
import redis
from fastapi.testclient import TestClient

from app.organization.identity.infrastructure.repository import SqlAlchemyIdentityRepository
from app.organization.workspace.application.service import WorkspaceApplicationService
from app.organization.workspace.infrastructure.repository import SqlAlchemyWorkspaceRepository
from app.platform.companies.infrastructure.repository import SqlAlchemyCompanyRepository
from app.shared_kernel.domain.exceptions import NotFoundError
from app.shared_kernel.infrastructure.cache.cache_service import (
    CacheService,
    cache_service,
    invalidate_after_commit,
)
from app.shared_kernel.infrastructure.cache.redis_client import (
    clear_redis_client,
    get_redis_client,
    ping_redis,
)
from app.shared_kernel.infrastructure.db.session import company_session, owner_transaction
from app.shared_kernel.infrastructure.realtime.ws_hub import RealtimeNotificationHub
from app.shared_kernel.infrastructure.security.rate_limiter import SlidingWindowRateLimiter

LOCAL_REDIS_URL = os.environ.get("REDIS_URL") or "redis://127.0.0.1:6380/0"


def _is_local_redis_reachable() -> bool:
    try:
        client = redis.Redis.from_url(
            LOCAL_REDIS_URL,
            socket_timeout=0.5,
            socket_connect_timeout=0.5,
            decode_responses=True,
        )
        try:
            return bool(client.ping())
        finally:
            client.close()
    except Exception:
        return False


requires_redis = pytest.mark.skipif(
    not _is_local_redis_reachable(),
    reason=f"Local Redis not reachable at {LOCAL_REDIS_URL}",
)


class _FakeWebSocket:
    def __init__(self) -> None:
        self.messages: list[dict[str, Any]] = []
        self.closed: bool = False
        self.close_code: int | None = None
        self.close_reason: str | None = None

    async def send_json(self, data: dict[str, Any]) -> None:
        self.messages.append(data)

    async def close(self, code: int = 1000, reason: str = "") -> None:
        self.closed = True
        self.close_code = code
        self.close_reason = reason


class _BrokenRedisClient:
    def get(self, *_args: Any, **_kwargs: Any) -> Any:
        raise redis.ConnectionError("Redis simulated outage")

    def set(self, *_args: Any, **_kwargs: Any) -> Any:
        raise redis.ConnectionError("Redis simulated outage")

    def delete(self, *_args: Any, **_kwargs: Any) -> Any:
        raise redis.ConnectionError("Redis simulated outage")

    def scan(self, *_args: Any, **_kwargs: Any) -> Any:
        raise redis.ConnectionError("Redis simulated outage")

    def eval(self, *_args: Any, **_kwargs: Any) -> Any:
        raise redis.ConnectionError("Redis simulated outage")

    def register_script(self, *_args: Any, **_kwargs: Any) -> Any:
        def _boom(*_a: Any, **_kw: Any) -> Any:
            raise redis.ConnectionError("Redis simulated outage")

        return _boom

    def publish(self, *_args: Any, **_kwargs: Any) -> Any:
        raise redis.ConnectionError("Redis simulated outage")

    def ping(self) -> bool:
        raise redis.ConnectionError("Redis simulated outage")


def test_cache_service_graceful_fallback_when_disabled_or_broken(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    svc = CacheService()
    try:
        # 1. REDIS_URL unset -> disabled, safe no-ops
        monkeypatch.delenv("REDIS_URL", raising=False)
        clear_redis_client()
        assert get_redis_client() is None
        assert ping_redis() is False

        assert svc.set_json("demo", "k1", {"ok": True}, ttl_seconds=30) is False
        assert svc.get_json("demo", "k1") is None
        svc.delete("demo", "k1")
        assert svc.delete_pattern("demo", "*") == 0
        metrics = svc.get_metrics()
        assert metrics["enabled"] is False
        assert metrics["connected"] is False
        assert metrics["errors"] == 0

        # 2. Redis client raises ConnectionError -> fail-open, increments errors
        monkeypatch.setattr(
            "app.shared_kernel.infrastructure.cache.cache_service.get_redis_client",
            lambda: _BrokenRedisClient(),
        )
        assert svc.set_json("demo", "k2", {"ok": True}, ttl_seconds=30) is False
        assert svc.get_json("demo", "k2") is None
        svc.delete("demo", "k2")
        assert svc.delete_pattern("demo", "*") == 0
        broken_metrics = svc.get_metrics()
        assert broken_metrics["errors"] >= 4
    finally:
        clear_redis_client()


@requires_redis
def test_cache_service_real_redis_get_set_ttl_delete_pattern_and_metrics(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ns = f"testns_{uuid4().hex[:8]}"
    svc = CacheService()
    try:
        monkeypatch.setenv("REDIS_URL", LOCAL_REDIS_URL)
        clear_redis_client()
        assert ping_redis() is True

        svc.reset_metrics()
        assert svc.get_json(ns, "missing") is None
        assert svc.set_json(ns, "item:1", {"hello": "world", "n": 42}, ttl_seconds=30) is True
        assert svc.get_json(ns, "item:1") == {"hello": "world", "n": 42}

        metrics = svc.get_metrics()
        assert metrics["enabled"] is True
        assert metrics["connected"] is True
        assert metrics["hits"] == 1
        assert metrics["misses"] == 1
        assert metrics["hit_ratio_pct"] == 50.0
        assert metrics["errors"] == 0

        # Delete single key
        svc.delete(ns, "item:1")
        assert svc.get_json(ns, "item:1") is None
        assert svc.get_metrics()["invalidations"] >= 1

        # Pattern delete via SCAN
        svc.set_json(ns, "tenantA:en", {"v": 1}, ttl_seconds=30)
        svc.set_json(ns, "tenantA:vi", {"v": 2}, ttl_seconds=30)
        svc.set_json(ns, "tenantB:en", {"v": 3}, ttl_seconds=30)
        deleted = svc.delete_pattern(ns, "tenantA:*")
        assert deleted == 2
        assert svc.get_json(ns, "tenantA:en") is None
        assert svc.get_json(ns, "tenantA:vi") is None
        assert svc.get_json(ns, "tenantB:en") == {"v": 3}

        # Short TTL expiry
        assert svc.set_json(ns, "short", {"ephemeral": True}, ttl_seconds=1) is True
        assert svc.get_json(ns, "short") == {"ephemeral": True}
        time.sleep(1.2)
        assert svc.get_json(ns, "short") is None
    finally:
        svc.delete_pattern(ns, "*")
        clear_redis_client()


@requires_redis
def test_company_ctx_and_principal_caching_with_strict_invalidation(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _ = client
    company_repo = SqlAlchemyCompanyRepository()
    identity_repo = SqlAlchemyIdentityRepository()
    temp_email = f"tech-cache-{uuid4().hex[:8]}@example.test"
    temp_user_id: UUID | None = None
    kuro_ctx = company_repo.get_active_company_by_slug("kuro-group")

    try:
        monkeypatch.setenv("REDIS_URL", LOCAL_REDIS_URL)
        clear_redis_client()
        cache_service.delete("company_ctx", "kuro-group")
        cache_service.reset_metrics()

        # 1. CompanyContext miss -> populate -> hit
        ctx_first = company_repo.get_active_company_by_slug("kuro-group")
        misses_after_first = cache_service.get_metrics()["misses"]
        ctx_second = company_repo.get_active_company_by_slug("kuro-group")
        hits_after_second = cache_service.get_metrics()["hits"]
        assert ctx_first == ctx_second
        assert misses_after_first >= 1
        assert hits_after_second >= 1

        # 2. Suspending company IMMEDIATELY invalidates company_ctx and principal caches
        company_repo.update_company_status(kuro_ctx.company_id, "suspended")
        with pytest.raises(NotFoundError):
            company_repo.get_active_company_by_slug("kuro-group")

        # Restore active status -> immediately resolvable again
        company_repo.update_company_status(kuro_ctx.company_id, "active")
        restored = company_repo.get_active_company_by_slug("kuro-group")
        assert restored.company_id == kuro_ctx.company_id

        # 3. Principal caching + strict expiry & revocation enforcement
        future_exp = datetime.now(UTC) + timedelta(minutes=30)
        tech = identity_repo.upsert_temp_maintenance_membership(
            kuro_ctx.company_id,
            email=temp_email,
            full_name="Cache Test Tech",
            password_hash="unused-hash",
            expires_at=future_exp,
            notes="pr2 cache test",
        )
        temp_user_id = UUID(str(tech["user_id"]))
        cache_service.delete("principal", str(temp_user_id))
        cache_service.reset_metrics()

        p1 = identity_repo.load_principal_by_user_id(temp_user_id)
        assert p1 is not None
        assert "kuro-group" in p1.memberships
        p2 = identity_repo.load_principal_by_user_id(temp_user_id)
        assert p2 is not None
        assert cache_service.get_metrics()["hits"] >= 1

        # Simulate stale cached principal whose temp membership has ALREADY expired
        expired_iso = (datetime.now(UTC) - timedelta(seconds=5)).isoformat()
        cache_service.set_json(
            "principal",
            str(temp_user_id),
            {
                "user_id": str(temp_user_id),
                "email": temp_email,
                "full_name": "Cache Test Tech",
                "is_platform_admin": False,
                "memberships": {
                    "kuro-group": {
                        "role": "maintenance_tech",
                        "branch_id": None,
                        "is_temp_maintenance": True,
                        "expires_at": expired_iso,
                    }
                },
            },
            ttl_seconds=60,
        )
        # MUST NOT admit expired temp technician even on cache hit!
        expired_principal = identity_repo.load_principal_by_user_id(temp_user_id)
        assert expired_principal is None

        # Re-populate valid principal in cache, then revoke -> MUST immediately invalidate!
        cache_service.delete("principal", str(temp_user_id))
        p_valid = identity_repo.load_principal_by_user_id(temp_user_id)
        assert p_valid is not None
        identity_repo.revoke_temp_maintenance_membership(kuro_ctx.company_id, temp_user_id)
        p_after_revoke = identity_repo.load_principal_by_user_id(temp_user_id)
        assert p_after_revoke is None
    finally:
        company_repo.update_company_status(kuro_ctx.company_id, "active")
        if temp_user_id is not None:
            identity_repo.revoke_temp_maintenance_membership(kuro_ctx.company_id, temp_user_id)
        clear_redis_client()


@requires_redis
def test_workspace_and_public_portal_cache_invalidation(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _ = client
    company_repo = SqlAlchemyCompanyRepository()
    ws_repo = SqlAlchemyWorkspaceRepository()
    ws_svc = WorkspaceApplicationService(ws_repo)
    ctx = company_repo.get_active_company_by_slug("kuro-group")
    orig_cfg = ws_repo.get_config(ctx)

    try:
        monkeypatch.setenv("REDIS_URL", LOCAL_REDIS_URL)
        clear_redis_client()
        cache_service.delete("workspace", str(ctx.company_id))
        cache_service.delete_pattern("public_portal", f"{ctx.company_id}:*")
        cache_service.reset_metrics()

        # 1. Workspace config cache hit
        w1 = ws_repo.get_config(ctx)
        w2 = ws_repo.get_config(ctx)
        assert w1["brand_name"] == w2["brand_name"]
        assert cache_service.get_metrics()["hits"] >= 1

        # 2. Public portal cache hit
        hits_before_portal = cache_service.get_metrics()["hits"]
        p1 = ws_svc.get_public_portal(
            ctx, cloud_provider="local", lang="en", apply_home_limits=True
        )
        p2 = ws_svc.get_public_portal(
            ctx, cloud_provider="local", lang="en", apply_home_limits=True
        )
        assert p1["ui_config"]["brand_name"] == p2["ui_config"]["brand_name"]
        assert cache_service.get_metrics()["hits"] > hits_before_portal

        # 3. Updating workspace config invalidates BOTH workspace and public_portal caches
        new_brand = f"Kuro Cached {uuid4().hex[:6]}"
        updated_translations = dict(orig_cfg.get("translations") or {})
        updated_translations["en"] = {
            **dict(updated_translations.get("en") or {}),
            "brand_name": new_brand,
        }
        ws_repo.update_config(
            ctx,
            {
                "brand_name": new_brand,
                "tagline": orig_cfg["tagline"],
                "accent_color": orig_cfg["accent_color"],
                "surface_theme": orig_cfg["surface_theme"],
                "seo_title": orig_cfg["seo_title"],
                "seo_description": orig_cfg["seo_description"],
                "seo_keywords": orig_cfg["seo_keywords"],
                "header_menu": orig_cfg["header_menu"],
                "homepage_blocks": orig_cfg["homepage_blocks"],
                "sidebar_items": orig_cfg["sidebar_items"],
                "dashboard_panels": orig_cfg["dashboard_panels"],
                "translations": updated_translations,
            },
            actor_email="owner@kuro.dev",
            actor_role="company_owner",
        )
        w3 = ws_repo.get_config(ctx)
        assert w3["brand_name"] == new_brand
        p3 = ws_svc.get_public_portal(
            ctx, cloud_provider="local", lang="en", apply_home_limits=True
        )
        assert p3["ui_config"]["brand_name"] == new_brand
    finally:
        ws_repo.update_config(
            ctx,
            {
                "brand_name": orig_cfg["brand_name"],
                "tagline": orig_cfg["tagline"],
                "accent_color": orig_cfg["accent_color"],
                "surface_theme": orig_cfg["surface_theme"],
                "seo_title": orig_cfg["seo_title"],
                "seo_description": orig_cfg["seo_description"],
                "seo_keywords": orig_cfg["seo_keywords"],
                "header_menu": orig_cfg["header_menu"],
                "homepage_blocks": orig_cfg["homepage_blocks"],
                "sidebar_items": orig_cfg["sidebar_items"],
                "dashboard_panels": orig_cfg["dashboard_panels"],
                "translations": orig_cfg.get("translations"),
            },
            actor_email="owner@kuro.dev",
            actor_role="company_owner",
        )
        clear_redis_client()


def test_rate_limiter_memory_fallback_when_redis_unset_or_down(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    limiter = SlidingWindowRateLimiter(max_keys=100)
    try:
        # 1. REDIS_URL unset -> memory backend
        monkeypatch.delenv("REDIS_URL", raising=False)
        clear_redis_client()
        assert limiter.backend_name == "memory"

        key = f"ip:{uuid4().hex[:8]}"
        for _ in range(3):
            allowed, retry_after = limiter.check_and_record(
                "test_mem", key, limit=3, window_seconds=10
            )
            assert allowed is True
            assert retry_after == 0
        allowed, retry_after = limiter.check_and_record("test_mem", key, limit=3, window_seconds=10)
        assert allowed is False
        assert retry_after >= 1

        # 2. Redis client raises ConnectionError -> graceful memory fallback
        limiter.reset()
        monkeypatch.setattr(
            "app.shared_kernel.infrastructure.security.rate_limiter.get_redis_client",
            lambda: _BrokenRedisClient(),
        )
        key2 = f"ip:{uuid4().hex[:8]}"
        for _ in range(2):
            allowed, retry_after = limiter.check_and_record(
                "test_err", key2, limit=2, window_seconds=10
            )
            assert allowed is True
            assert retry_after == 0
        allowed, retry_after = limiter.check_and_record(
            "test_err", key2, limit=2, window_seconds=10
        )
        assert allowed is False
        assert retry_after >= 1
    finally:
        limiter.reset()
        clear_redis_client()


@requires_redis
def test_rate_limiter_redis_lua_cross_node_enforcement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    limiter_a = SlidingWindowRateLimiter(max_keys=100)
    limiter_b = SlidingWindowRateLimiter(max_keys=100)
    bucket = f"lua_test_{uuid4().hex[:8]}"
    key = f"client:{uuid4().hex[:8]}"
    try:
        monkeypatch.setenv("REDIS_URL", LOCAL_REDIS_URL)
        clear_redis_client()
        assert limiter_a.backend_name == "redis"
        assert limiter_b.backend_name == "redis"

        # 2 hits on Node A + 1 hit on Node B = 3 (limit=3) -> all allowed
        assert limiter_a.check_and_record(bucket, key, limit=3, window_seconds=5) == (True, 0)
        assert limiter_a.check_and_record(bucket, key, limit=3, window_seconds=5) == (True, 0)
        assert limiter_b.check_and_record(bucket, key, limit=3, window_seconds=5) == (True, 0)

        # 4th hit on Node B -> atomically blocked by Redis Lua script!
        allowed, retry_after = limiter_b.check_and_record(bucket, key, limit=3, window_seconds=5)
        assert allowed is False
        assert 1 <= retry_after <= 5

        # Reset clears Redis keys -> allowed again
        limiter_a.reset()
        assert limiter_b.check_and_record(bucket, key, limit=3, window_seconds=5) == (True, 0)
    finally:
        limiter_a.reset()
        clear_redis_client()


@requires_redis
def test_ws_hub_redis_pubsub_cross_node_fanout_and_eviction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _run() -> None:
        node_a = RealtimeNotificationHub()
        node_b = RealtimeNotificationHub()
        assert node_a.get_pubsub_status()["node_id"] != node_b.get_pubsub_status()["node_id"]

        loop = asyncio.get_running_loop()
        node_a.bind_loop(loop)
        node_b.bind_loop(loop)

        ws_a = _FakeWebSocket()
        ws_b = _FakeWebSocket()
        uid_a = f"user-a-{uuid4().hex[:6]}"
        uid_b = f"user-b-{uuid4().hex[:6]}"
        channel = f"tenant:pubsub-{uuid4().hex[:8]}"

        try:
            node_a.start_pubsub()
            node_b.start_pubsub()

            assert node_a.get_pubsub_status()["active"] is True
            assert node_b.get_pubsub_status()["active"] is True

            await node_a.register(channel, ws_a, user_id=uid_a, role="company_owner")
            await node_b.register(channel, ws_b, user_id=uid_b, role="seller")

            # Publish on Node A -> delivered locally to ws_a (once) AND via Redis Pub/Sub to ws_b
            node_a.publish(
                channel,
                "order.paid",
                "Cross-node Order",
                "Delivered from Node A to Node B",
            )

            deadline = time.monotonic() + 3.0
            while len(ws_b.messages) < 1 and time.monotonic() < deadline:
                await asyncio.sleep(0.05)

            # Give a tiny grace window to confirm zero duplicate self-delivery on Node A
            await asyncio.sleep(0.15)

            assert len(ws_a.messages) == 1
            assert len(ws_b.messages) == 1
            assert ws_b.messages[0]["notification"]["title"] == "Cross-node Order"
            assert node_a.get_pubsub_status()["published"] >= 1
            assert node_b.get_pubsub_status()["received_remote"] >= 1

            # Evict user_b from Node A -> closes ws_b on Node B via Redis Pub/Sub control event!
            node_a.evict_user(uid_b, code=4401, reason="Revoked from Node A")

            deadline = time.monotonic() + 3.0
            while not ws_b.closed and time.monotonic() < deadline:
                await asyncio.sleep(0.05)

            assert ws_b.closed is True
            assert ws_b.close_code == 4401
            assert ws_a.closed is False
        finally:
            node_a.stop_pubsub()
            node_b.stop_pubsub()
            node_a.reset(clear_loop=True)
            node_b.reset(clear_loop=True)

    try:
        monkeypatch.setenv("REDIS_URL", LOCAL_REDIS_URL)
        clear_redis_client()
        asyncio.run(_run())
    finally:
        clear_redis_client()


def test_health_ready_exposes_redis_and_db_pool_telemetry(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    try:
        # 1. With REDIS_URL unset -> graceful degraded status, still HTTP 200 ready
        monkeypatch.delenv("REDIS_URL", raising=False)
        clear_redis_client()
        resp_no_redis = client.get("/api/health/ready")
        assert resp_no_redis.status_code == 200, resp_no_redis.text
        body = resp_no_redis.json()
        assert body["status"] == "ready"
        assert "db_pools" in body
        assert "redis" in body
        redis_info = body["redis"]
        assert redis_info["configured"] is False
        assert redis_info["connected"] is False
        assert redis_info["rate_limiter_backend"] == "memory"
        for k in (
            "enabled",
            "connected",
            "hits",
            "misses",
            "hit_ratio_pct",
            "invalidations",
            "errors",
        ):
            assert k in redis_info["cache"]
        for k in ("enabled", "active", "node_id", "published", "received_remote"):
            assert k in redis_info["ws_pubsub"]

        # 2. With live Redis configured (if reachable) -> connected=True, backend="redis"
        if _is_local_redis_reachable():
            monkeypatch.setenv("REDIS_URL", LOCAL_REDIS_URL)
            clear_redis_client()
            resp_redis = client.get("/api/health/ready")
            assert resp_redis.status_code == 200, resp_redis.text
            r_info = resp_redis.json()["redis"]
            assert r_info["configured"] is True
            assert r_info["connected"] is True
            assert r_info["rate_limiter_backend"] == "redis"
            assert r_info["cache"]["enabled"] is True
            assert r_info["cache"]["connected"] is True
    finally:
        clear_redis_client()


@requires_redis
def test_post_commit_cache_invalidation_discards_on_rollback_and_flushes_on_commit(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _ = client
    company_repo = SqlAlchemyCompanyRepository()
    ws_repo = SqlAlchemyWorkspaceRepository()
    ctx = company_repo.get_active_company_by_slug("kuro-group")
    ns = f"txtest_{uuid4().hex[:8]}"

    try:
        monkeypatch.setenv("REDIS_URL", LOCAL_REDIS_URL)
        clear_redis_client()

        # 1. Rolled-back owner_transaction() MUST NOT invalidate cached Redis keys
        assert cache_service.set_json(ns, "owner_key", {"state": "cached"}, ttl_seconds=60) is True
        with pytest.raises(RuntimeError, match="force owner rollback"), owner_transaction() as conn:
            invalidate_after_commit(conn, delete=(ns, "owner_key"))
            # Must remain cached BEFORE commit as well
            assert cache_service.get_json(ns, "owner_key") == {"state": "cached"}
            raise RuntimeError("force owner rollback")
        assert cache_service.get_json(ns, "owner_key") == {"state": "cached"}

        # 2. Committed owner_transaction() invalidates strictly AFTER commit
        with owner_transaction() as conn:
            invalidate_after_commit(conn, delete=(ns, "owner_key"))
            assert cache_service.get_json(ns, "owner_key") == {"state": "cached"}
        assert cache_service.get_json(ns, "owner_key") is None

        # 3. Rolled-back company_session() with real repository call (conn=conn) preserves cache
        cache_service.delete("workspace", str(ctx.company_id))
        ws_before = ws_repo.get_config(ctx)
        assert cache_service.get_json("workspace", str(ctx.company_id)) is not None

        with (
            pytest.raises(RuntimeError, match="force company rollback"),
            company_session(ctx) as conn,
        ):
            ws_repo.ensure_default_workspace_config(
                ctx,
                brand_name=ws_before["brand_name"],
                conn=conn,
            )
            assert cache_service.get_json("workspace", str(ctx.company_id)) is not None
            raise RuntimeError("force company rollback")
        assert cache_service.get_json("workspace", str(ctx.company_id)) is not None

        # 4. Committed company_session() flushes queued invalidation after commit
        with company_session(ctx) as conn:
            ws_repo.ensure_default_workspace_config(
                ctx,
                brand_name=ws_before["brand_name"],
                conn=conn,
            )
            assert cache_service.get_json("workspace", str(ctx.company_id)) is not None
        assert cache_service.get_json("workspace", str(ctx.company_id)) is None
    finally:
        cache_service.delete_pattern(ns, "*")
        clear_redis_client()


@requires_redis
def test_ws_hub_pubsub_survives_malformed_evict_payload_and_keeps_delivering(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _run() -> None:
        node_a = RealtimeNotificationHub()
        node_b = RealtimeNotificationHub()
        loop = asyncio.get_running_loop()
        node_a.bind_loop(loop)
        node_b.bind_loop(loop)

        ws_b = _FakeWebSocket()
        uid_b = f"user-b-{uuid4().hex[:6]}"
        channel = f"tenant:malformed-{uuid4().hex[:8]}"

        try:
            node_a.start_pubsub()
            node_b.start_pubsub()
            await node_b.register(channel, ws_b, user_id=uid_b, role="seller")

            redis_client = get_redis_client()
            assert redis_client is not None
            pubsub_ch = node_b._pubsub_channel()

            # Inject malformed payloads directly onto the Redis Pub/Sub broadcast channel
            redis_client.publish(pubsub_ch, "not-valid-json{")
            redis_client.publish(
                pubsub_ch,
                json.dumps(
                    {
                        "type": "evict_user",
                        "origin_node": "rogue-node",
                        "user_id": "someone-else",
                        "code": "not-an-int",
                    }
                ),
            )
            redis_client.publish(
                pubsub_ch,
                json.dumps(
                    {
                        "type": "notification",
                        "origin_node": "rogue-node",
                        "channel": channel,
                        "notification": "not-a-dict",
                    }
                ),
            )

            await asyncio.sleep(0.15)
            # Listener thread MUST still be alive and active
            assert node_b.get_pubsub_status()["active"] is True
            assert ws_b.closed is False

            # Subsequent valid broadcast from node_a MUST still deliver to ws_b
            node_a.publish(
                channel,
                "order.paid",
                "Still Alive After Malformed Payload",
                "Pub/Sub listener survived malformed evict_user payload",
            )
            deadline = time.monotonic() + 3.0
            while len(ws_b.messages) < 1 and time.monotonic() < deadline:
                await asyncio.sleep(0.05)

            assert len(ws_b.messages) == 1
            assert ws_b.messages[0]["notification"]["title"] == (
                "Still Alive After Malformed Payload"
            )
        finally:
            node_a.stop_pubsub()
            node_b.stop_pubsub()
            node_a.reset(clear_loop=True)
            node_b.reset(clear_loop=True)

    try:
        monkeypatch.setenv("REDIS_URL", LOCAL_REDIS_URL)
        clear_redis_client()
        asyncio.run(_run())
    finally:
        clear_redis_client()
