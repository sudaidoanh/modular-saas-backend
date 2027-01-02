from __future__ import annotations

import time
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from starlette.websockets import WebSocketDisconnect

from app.organization.audit.infrastructure.repository import SqlAlchemyOutboxRepository
from app.platform.companies.infrastructure.repository import SqlAlchemyCompanyRepository
from app.shared_kernel.infrastructure.db.session import company_session
from app.shared_kernel.infrastructure.realtime.dynamic_outbox_queue import (
    DynamicOutboxQueueManager,
    dynamic_outbox_queue,
)
from app.shared_kernel.infrastructure.realtime.ws_hub import notification_hub
from tests.conftest import login_as


def test_immediate_outbox_dispatch_relays_without_manual_relay(client: TestClient) -> None:
    _ = client  # ensure lifespan & seed are initialized
    ctx = SqlAlchemyCompanyRepository().get_active_company_by_slug("kuro-group")
    outbox_repo = SqlAlchemyOutboxRepository()
    delivered: list[dict[str, Any]] = []

    class _DeliveringMail:
        def send_email(
            self,
            to_email: str,
            subject: str,
            body_text: str,
            html_body: str | None = None,
        ) -> dict[str, Any]:
            delivered.append({"to_email": to_email, "subject": subject, "body_text": body_text})
            return {"delivered": True, "to": to_email, "subject": subject}

    def _processor(company_slug: str, event_id: str | None) -> dict[str, int]:
        c = SqlAlchemyCompanyRepository().get_active_company_by_slug(company_slug)
        return outbox_repo.relay_pending_events(
            c,
            _DeliveringMail(),
            max_batch=10,
            target_event_id=event_id,
        )

    event_id: str | None = None
    agg_id = f"auto-dispatch-{uuid4().hex[:10]}"
    notification_hub.reset()
    dynamic_outbox_queue.configure(
        min_queues=1,
        max_queues=4,
        scale_up_depth_threshold=4,
        scale_up_latency_ms=250.0,
        scale_down_idle_seconds=30.0,
        auto_dispatch_enabled=True,
        processor=_processor,
        reset_stats=True,
    )
    dynamic_outbox_queue.start()

    try:
        ev = outbox_repo.enqueue_event(
            ctx=ctx,
            aggregate_type="phase4b_test",
            aggregate_id=agg_id,
            event_type="email.phase4b_immediate",
            payload={
                "to_email": "immediate@example.test",
                "subject": "Immediate Outbox Relay",
                "body_text": "Dispatched post-commit automatically",
            },
            max_attempts=3,
        )
        event_id = ev["id"]

        assert dynamic_outbox_queue.wait_until_idle(timeout=5.0)

        sent_rows, _ = outbox_repo.list_events_paginated(ctx, status="sent", page=1, page_size=50)
        matched = next((row for row in sent_rows if row["id"] == event_id), None)
        assert matched is not None, "Expected outbox event to be automatically relayed to 'sent'"
        assert matched["status"] == "sent"
        assert matched["attempts"] == 1
        assert any(item["to_email"] == "immediate@example.test" for item in delivered)

        # Verify tenant notification emitted on relay
        tenant_notifs = notification_hub.list_notifications("tenant:kuro-group", limit=20)
        assert any(n["event_type"] == "outbox.relayed" for n in tenant_notifs)
    finally:
        dynamic_outbox_queue.reset_to_settings()
        dynamic_outbox_queue.start()
        if event_id:
            with company_session(ctx) as conn:
                conn.execute(
                    text("DELETE FROM outbox_events WHERE id = :id"),
                    {"id": UUID(event_id)},
                )


def test_post_commit_dispatch_skips_rolled_back_transaction(client: TestClient) -> None:
    _ = client
    ctx = SqlAlchemyCompanyRepository().get_active_company_by_slug("kuro-group")
    outbox_repo = SqlAlchemyOutboxRepository()
    dispatched_events: list[tuple[str, str | None]] = []

    def _recording_processor(company_slug: str, event_id: str | None) -> dict[str, int]:
        dispatched_events.append((company_slug, event_id))
        return {"relayed_count": 0, "failed_count": 0, "dead_lettered_count": 0}

    dynamic_outbox_queue.configure(
        min_queues=1,
        max_queues=2,
        auto_dispatch_enabled=True,
        processor=_recording_processor,
        reset_stats=True,
    )
    dynamic_outbox_queue.start()

    try:
        with pytest.raises(RuntimeError, match="forced rollback"), company_session(ctx) as conn:
            outbox_repo.enqueue_event(
                ctx=ctx,
                aggregate_type="rollback_probe",
                aggregate_id=f"rb-{uuid4().hex[:8]}",
                event_type="email.rollback_probe",
                payload={"to_email": "rb@example.test", "subject": "RB", "body_text": "RB"},
                conn=conn,
            )
            raise RuntimeError("forced rollback")

        assert dynamic_outbox_queue.wait_until_idle(timeout=2.0)
        assert dispatched_events == []
    finally:
        dynamic_outbox_queue.reset_to_settings()
        dynamic_outbox_queue.start()


def test_dynamic_outbox_queue_scales_up_under_burst_and_scales_down_when_idle() -> None:
    processed: list[str] = []
    notification_hub.reset()

    def _slow_processor(company_slug: str, event_id: str | None) -> dict[str, int]:
        time.sleep(0.06)
        processed.append(f"{company_slug}:{event_id}")
        return {"relayed_count": 1, "failed_count": 0, "dead_lettered_count": 0}

    manager = DynamicOutboxQueueManager(
        min_queues=1,
        max_queues=4,
        scale_up_depth_threshold=2,
        scale_up_latency_ms=250.0,
        scale_down_idle_seconds=0.05,
        auto_dispatch_enabled=True,
        processor=_slow_processor,
    )
    manager.start()
    try:
        for i in range(12):
            manager.enqueue("kuro-group", f"evt-{i}")

        burst_metrics = manager.get_metrics()
        assert burst_metrics["active_queues"] >= 2
        assert burst_metrics["scale_up_count"] >= 1
        assert any(ev["action"] == "scale_up" for ev in burst_metrics["recent_scale_events"])

        # Scale-up notifications emitted to both platform aggregate and tenant channels
        platform_notifs = notification_hub.list_notifications("platform", limit=20)
        tenant_notifs = notification_hub.list_notifications("tenant:kuro-group", limit=20)
        assert any(n["event_type"] == "outbox.queue_scaled_up" for n in platform_notifs)
        assert any(n["event_type"] == "outbox.queue_scaled_up" for n in tenant_notifs)

        assert manager.wait_until_idle(timeout=5.0)
        assert len(processed) == 12

        # Wait past idle threshold and trigger scale-down rebalance
        time.sleep(0.08)
        manager.rebalance_idle()

        idle_metrics = manager.get_metrics()
        assert idle_metrics["active_queues"] == 1
        assert idle_metrics["scale_down_count"] >= 1
        assert any(ev["action"] == "scale_down" for ev in idle_metrics["recent_scale_events"])
        assert idle_metrics["total_relayed"] == 12
    finally:
        manager.stop()


def test_platform_websocket_isolation_and_live_delivery(client: TestClient) -> None:
    platform_token = login_as(client, "platform@nexus.dev")
    kuro_token = login_as(client, "owner@kuro.dev")
    notification_hub.reset()

    # 1. Missing / invalid token -> rejected with 4401
    with (
        pytest.raises(WebSocketDisconnect) as missing_exc,
        client.websocket_connect("/api/ws/platform"),
    ):
        pass
    assert missing_exc.value.code == 4401

    with (
        pytest.raises(WebSocketDisconnect) as invalid_exc,
        client.websocket_connect("/api/ws/platform?token=not-a-valid-jwt"),
    ):
        pass
    assert invalid_exc.value.code == 4401

    # 2. Tenant token attempting Platform WS -> rejected with 4403
    with (
        pytest.raises(WebSocketDisconnect) as tenant_exc,
        client.websocket_connect(f"/api/ws/platform?token={kuro_token}"),
    ):
        pass
    assert tenant_exc.value.code == 4403

    # 3. Platform admin connects -> receives connected snapshot, ping/pong, and live push
    with client.websocket_connect(f"/api/ws/platform?token={platform_token}") as ws:
        initial = ws.receive_json()
        assert initial["type"] == "connected"
        assert initial["channel"] == "platform"
        assert isinstance(initial["notifications"], list)

        stats_resp = client.get(
            "/api/platform/ops/outbox-queues",
            headers={"Authorization": f"Bearer {platform_token}"},
        )
        assert stats_resp.status_code == 200
        assert stats_resp.json()["connections"]["platform_connections"] >= 1

        ws.send_json({"type": "ping"})
        assert ws.receive_json() == {"type": "pong"}

        # Live push via real Platform REST endpoint (company status change -> same status)
        companies_resp = client.get(
            "/api/platform/companies?q=kuro-group",
            headers={"Authorization": f"Bearer {platform_token}"},
        )
        assert companies_resp.status_code == 200
        kuro = next(c for c in companies_resp.json() if c["slug"] == "kuro-group")
        patch_resp = client.patch(
            f"/api/platform/companies/{kuro['id']}/status",
            headers={"Authorization": f"Bearer {platform_token}"},
            json={"status": kuro["status"]},
        )
        assert patch_resp.status_code == 200, patch_resp.text

        pushed = ws.receive_json()
        assert pushed["type"] == "notification"
        assert pushed["channel"] == "platform"
        assert pushed["notification"]["event_type"] == "company.status_changed"
        assert pushed["notification"]["metadata"]["slug"] == "kuro-group"
        assert pushed["unread_count"] >= 1

    # Also verify Authorization: Bearer header auth works on Platform WS
    with client.websocket_connect(
        "/api/ws/platform",
        headers={"Authorization": f"Bearer {platform_token}"},
    ) as ws_hdr:
        initial_hdr = ws_hdr.receive_json()
        assert initial_hdr["type"] == "connected"
        assert initial_hdr["channel"] == "platform"


def test_tenant_websocket_isolation_and_live_delivery(client: TestClient) -> None:
    platform_token = login_as(client, "platform@nexus.dev")
    kuro_token = login_as(client, "owner@kuro.dev")
    volt_token = login_as(client, "owner@volt.dev")
    notification_hub.reset()

    # 1. Invalid token -> 4401
    with (
        pytest.raises(WebSocketDisconnect) as invalid_exc,
        client.websocket_connect("/api/ws/tenant/kuro-group?token=bad-token"),
    ):
        pass
    assert invalid_exc.value.code == 4401

    # 2. Platform admin attempting Tenant WS -> 4403
    with (
        pytest.raises(WebSocketDisconnect) as plat_exc,
        client.websocket_connect(f"/api/ws/tenant/kuro-group?token={platform_token}"),
    ):
        pass
    assert plat_exc.value.code == 4403

    # 3. Cross-tenant owner (volt.dev) attempting kuro-group WS -> 4403
    with (
        pytest.raises(WebSocketDisconnect) as cross_exc,
        client.websocket_connect(f"/api/ws/tenant/kuro-group?token={volt_token}"),
    ):
        pass
    assert cross_exc.value.code == 4403

    # 4. Authorized tenant owner connects -> receives snapshot + live push
    with client.websocket_connect(f"/api/ws/tenant/kuro-group?token={kuro_token}") as ws:
        initial = ws.receive_json()
        assert initial["type"] == "connected"
        assert initial["channel"] == "tenant:kuro-group"
        assert isinstance(initial["notifications"], list)

        ws.send_json({"type": "ping"})
        assert ws.receive_json() == {"type": "pong"}

        # Publishing to another tenant or platform must NOT leak into kuro-group WS
        notification_hub.publish_platform("billing.monthly_close", "Platform Close", "Done")
        notification_hub.publish_tenant("volt-tech", "module.subscribed", "Volt", "Sub")
        notification_hub.publish_tenant(
            "kuro-group",
            "module.subscribed",
            "Module Enabled",
            "Blog CMS module enabled",
            severity="success",
            metadata={"module_code": "blog"},
        )
        pushed = ws.receive_json()
        assert pushed["type"] == "notification"
        assert pushed["channel"] == "tenant:kuro-group"
        assert pushed["notification"]["event_type"] == "module.subscribed"
        assert pushed["notification"]["metadata"]["module_code"] == "blog"


def test_rest_notifications_and_queue_telemetry_rbac(client: TestClient) -> None:
    platform_token = login_as(client, "platform@nexus.dev")
    kuro_token = login_as(client, "owner@kuro.dev")
    seller_token = login_as(client, "seller@kuro.dev")

    platform_headers = {"Authorization": f"Bearer {platform_token}"}
    kuro_headers = {"Authorization": f"Bearer {kuro_token}", "X-Company-Slug": "kuro-group"}
    seller_headers = {"Authorization": f"Bearer {seller_token}", "X-Company-Slug": "kuro-group"}
    platform_as_tenant_headers = {
        "Authorization": f"Bearer {platform_token}",
        "X-Company-Slug": "kuro-group",
    }

    notification_hub.reset()
    notification_hub.publish_platform("company.provisioned", "Provisioned", "New company ready")
    notification_hub.publish_tenant("kuro-group", "team.invited", "Team Invite", "Invited member")

    # Platform REST endpoints: allow Platform Admin (200), reject Tenant (403)
    plat_q = client.get("/api/platform/ops/outbox-queues", headers=platform_headers)
    assert plat_q.status_code == 200, plat_q.text
    plat_q_body = plat_q.json()
    assert "active_queues" in plat_q_body
    assert "total_depth" in plat_q_body
    assert isinstance(plat_q_body.get("connections"), dict)
    assert "platform_connections" in plat_q_body["connections"]
    assert "tenant_connections" in plat_q_body["connections"]

    assert client.get("/api/platform/ops/outbox-queues", headers=kuro_headers).status_code == 403

    plat_n = client.get("/api/platform/notifications", headers=platform_headers)
    assert plat_n.status_code == 200, plat_n.text
    assert plat_n.json()["unread_count"] >= 1
    assert any(n["event_type"] == "company.provisioned" for n in plat_n.json()["notifications"])
    assert client.get("/api/platform/notifications", headers=kuro_headers).status_code == 403

    plat_read = client.post("/api/platform/notifications/read-all", headers=platform_headers)
    assert plat_read.status_code == 200, plat_read.text
    assert plat_read.json()["marked_read"] >= 1
    assert (
        client.get("/api/platform/notifications", headers=platform_headers).json()["unread_count"]
        == 0
    )
    assert (
        client.post("/api/platform/notifications/read-all", headers=kuro_headers).status_code == 403
    )

    # Tenant REST endpoints: allow Tenant (200), reject Platform Admin (403)
    ten_q = client.get("/api/admin/audit/outbox/queue-status", headers=kuro_headers)
    assert ten_q.status_code == 200, ten_q.text
    assert "active_queues" in ten_q.json()
    assert (
        client.get(
            "/api/admin/audit/outbox/queue-status", headers=platform_as_tenant_headers
        ).status_code
        == 403
    )
    assert (
        client.get("/api/admin/audit/outbox/queue-status", headers=seller_headers).status_code
        == 403
    )

    ten_disp = client.post("/api/admin/audit/outbox/dispatch", headers=kuro_headers)
    assert ten_disp.status_code == 200, ten_disp.text
    assert "dispatched_count" in ten_disp.json()
    assert "queue_metrics" in ten_disp.json()
    assert (
        client.post(
            "/api/admin/audit/outbox/dispatch", headers=platform_as_tenant_headers
        ).status_code
        == 403
    )
    assert (
        client.post("/api/admin/audit/outbox/dispatch", headers=seller_headers).status_code == 403
    )

    ten_n = client.get("/api/admin/notifications", headers=kuro_headers)
    assert ten_n.status_code == 200, ten_n.text
    assert ten_n.json()["unread_count"] >= 1
    assert any(n["event_type"] == "team.invited" for n in ten_n.json()["notifications"])
    assert (
        client.get("/api/admin/notifications", headers=platform_as_tenant_headers).status_code
        == 403
    )
    # Seller has DASHBOARD_VIEW -> allowed to view tenant notifications
    assert client.get("/api/admin/notifications", headers=seller_headers).status_code == 200

    ten_read = client.post("/api/admin/notifications/read-all", headers=kuro_headers)
    assert ten_read.status_code == 200, ten_read.text
    assert ten_read.json()["marked_read"] >= 1
    assert client.get("/api/admin/notifications", headers=kuro_headers).json()["unread_count"] == 0
    assert (
        client.post(
            "/api/admin/notifications/read-all", headers=platform_as_tenant_headers
        ).status_code
        == 403
    )


def test_notification_hub_prunes_dead_sockets_without_blocking_live_subscribers() -> None:
    import asyncio

    from app.shared_kernel.infrastructure.realtime.ws_hub import RealtimeNotificationHub

    received: list[dict[str, Any]] = []

    class _DeadSocket:
        async def send_json(self, data: dict[str, Any]) -> None:
            _ = data
            raise RuntimeError("socket closed")

    class _HealthySocket:
        async def send_json(self, data: dict[str, Any]) -> None:
            received.append(data)

    async def _run() -> None:
        hub = RealtimeNotificationHub()
        hub.bind_loop(asyncio.get_running_loop())
        dead_ws = _DeadSocket()
        live_ws = _HealthySocket()
        await hub.register("tenant:kuro-group", dead_ws)
        await hub.register("tenant:kuro-group", live_ws)
        assert hub.connection_stats()["tenant_connections"] == 2

        hub.publish_tenant("kuro-group", "order.paid", "Order Paid", "Order #1 settled")
        await asyncio.sleep(0.05)

        assert len(received) == 1
        assert received[0]["notification"]["event_type"] == "order.paid"
        # Dead socket was pruned; healthy socket remains registered
        assert hub.connection_stats()["tenant_connections"] == 1

    asyncio.run(_run())


def test_suspended_company_owner_rejected_from_tenant_websocket(client: TestClient) -> None:
    platform_token = login_as(client, "platform@nexus.dev")
    platform_headers = {"Authorization": f"Bearer {platform_token}"}
    volt_token = login_as(client, "owner@volt.dev")

    companies_resp = client.get("/api/platform/companies?q=volt", headers=platform_headers)
    assert companies_resp.status_code == 200, companies_resp.text
    volt_company = next(c for c in companies_resp.json() if "volt" in str(c["slug"]))
    volt_id = str(volt_company["id"])
    volt_slug = str(volt_company["slug"])
    original_status = str(volt_company["status"])

    try:
        suspend_resp = client.patch(
            f"/api/platform/companies/{volt_id}/status",
            headers=platform_headers,
            json={"status": "suspended"},
        )
        assert suspend_resp.status_code == 200, suspend_resp.text

        with (
            pytest.raises(WebSocketDisconnect) as suspended_exc,
            client.websocket_connect(f"/api/ws/tenant/{volt_slug}?token={volt_token}"),
        ):
            pass
        assert suspended_exc.value.code == 4403
    finally:
        restore_resp = client.patch(
            f"/api/platform/companies/{volt_id}/status",
            headers=platform_headers,
            json={"status": original_status},
        )
        assert restore_resp.status_code == 200, restore_resp.text


def test_dynamic_outbox_queue_stop_drains_queued_jobs_cleanly() -> None:
    processed: list[str] = []

    def _processor(company_slug: str, event_id: str | None) -> dict[str, int]:
        time.sleep(0.02)
        processed.append(f"{company_slug}:{event_id}")
        return {"relayed_count": 1, "failed_count": 0, "dead_lettered_count": 0}

    manager = DynamicOutboxQueueManager(
        min_queues=1,
        max_queues=2,
        scale_up_depth_threshold=4,
        processor=_processor,
    )
    manager.start()
    for i in range(6):
        manager.enqueue("kuro-group", f"drain-{i}")

    manager.stop(timeout=5.0)
    assert len(processed) == 6
    assert manager.wait_until_idle(timeout=1.0)
    assert manager.get_metrics()["total_relayed"] == 6
