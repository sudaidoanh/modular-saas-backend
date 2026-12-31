from __future__ import annotations

import asyncio
import json
import logging
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.bootstrap.app_factory import create_app
from app.organization.audit import public as audit_public
from app.platform.companies import public as companies_public
from app.platform.payments import public as payments_public
from app.shared_kernel.infrastructure.config import Settings
from app.shared_kernel.infrastructure.db.alembic_runner import (
    downgrade_schema,
    get_alembic_revisions,
    list_alembic_heads,
    upgrade_company_core,
    upgrade_company_module,
)
from app.shared_kernel.infrastructure.db.session import (
    admin_transaction,
    company_session,
    owner_transaction,
)
from app.shared_kernel.infrastructure.observability.logging_config import (
    StructuredJsonFormatter,
    StructuredTextFormatter,
    configure_logging,
)
from app.shared_kernel.infrastructure.observability.middleware import (
    RequestIdMiddleware,
    _infer_company_slug,
    _is_trusted_gateway_peer,
)
from app.shared_kernel.infrastructure.observability.request_context import (
    REQUEST_ID_HEADER,
    bind_request_context,
    get_actor_email,
    get_company_slug,
    get_request_id,
    sanitize_or_generate_request_id,
    set_actor_email,
    set_company_slug,
)
from app.shared_kernel.infrastructure.realtime.dynamic_outbox_queue import (
    DynamicOutboxQueueManager,
    dynamic_outbox_queue,
)
from app.shared_kernel.infrastructure.realtime.ws_hub import notification_hub
from tests.conftest import login_as


def _is_valid_uuid4(value: str) -> bool:
    try:
        parsed = UUID(value)
    except ValueError:
        return False
    return parsed.version == 4


def test_request_id_context_and_sanitization() -> None:
    assert sanitize_or_generate_request_id("  trace-abc_01.xy  ") == "trace-abc_01.xy"
    assert _is_valid_uuid4(sanitize_or_generate_request_id(None))
    assert _is_valid_uuid4(sanitize_or_generate_request_id(""))
    assert _is_valid_uuid4(sanitize_or_generate_request_id("bad\r\nX-Injected: 1"))
    assert _is_valid_uuid4(sanitize_or_generate_request_id("a" * 65))
    assert _is_valid_uuid4(sanitize_or_generate_request_id("bad$char!"))

    assert get_request_id() is None
    with bind_request_context(
        request_id="req-ctx-01",
        company_slug="kuro-group",
        actor_email="owner@kuro.dev",
    ) as bound_id:
        assert bound_id == "req-ctx-01"
        assert get_request_id() == "req-ctx-01"
        assert get_company_slug() == "kuro-group"
        assert get_actor_email() == "owner@kuro.dev"
    assert get_request_id() is None
    assert get_company_slug() is None
    assert get_actor_email() is None

    # Inner ContextVar mutations MUST be reset when bind_request_context exits
    with bind_request_context(request_id="req-ctx-02"):
        set_company_slug("volt-labs")
        set_actor_email("owner@volt.dev")
        assert get_company_slug() == "volt-labs"
        assert get_actor_email() == "owner@volt.dev"
    assert get_request_id() is None
    assert get_company_slug() is None
    assert get_actor_email() is None

    # _infer_company_slug validates strictly against safe slug regex
    assert (
        _infer_company_slug({"type": "http", "headers": [(b"x-company-slug", b"kuro-group")]})
        == "kuro-group"
    )
    assert (
        _infer_company_slug({"type": "http", "headers": [(b"x-company-slug", b"evil\r\nFAKE LOG")]})
        is None
    )
    assert (
        _infer_company_slug({"type": "websocket", "path": "/api/ws/tenant/bad$slug", "headers": []})
        is None
    )


def test_structured_formatters_and_idempotent_logging_config() -> None:
    json_fmt = StructuredJsonFormatter()
    text_fmt = StructuredTextFormatter()

    with bind_request_context(request_id="fmt-trace-99", company_slug="kuro-group"):
        rec = logging.LogRecord(
            name="app.test.trace",
            level=logging.INFO,
            pathname=__file__,
            lineno=10,
            msg="hello %s",
            args=("world",),
            exc_info=None,
        )
        rec.method = "GET"
        rec.path = "/api/health/live"
        rec.status_code = 200
        rec.duration_ms = 1.23

        parsed = json.loads(json_fmt.format(rec))
        assert parsed["level"] == "INFO"
        assert parsed["logger"] == "app.test.trace"
        assert parsed["message"] == "hello world"
        assert parsed["request_id"] == "fmt-trace-99"
        assert parsed["company_slug"] == "kuro-group"
        assert parsed["method"] == "GET"
        assert parsed["path"] == "/api/health/live"
        assert parsed["status_code"] == 200
        assert parsed["duration_ms"] == 1.23
        assert "timestamp" in parsed

        rendered_text = text_fmt.format(rec)
        assert "[req=fmt-trace-99]" in rendered_text
        assert "[tenant=kuro-group]" in rendered_text
        assert "hello world" in rendered_text

    # Text formatter neutralizes CRLF & control-char log injection
    injected_rec = logging.LogRecord(
        name="app.test.inject",
        level=logging.WARNING,
        pathname=__file__,
        lineno=20,
        msg="user input\r\n2026-01-01 INFO forged",
        args=(),
        exc_info=None,
    )
    injected_rec.company_slug = "evil\ntenant"
    injected_rec.method = "GET\r"
    injected_rec.path = "/api/test\nforged\x00path"
    rendered_injected = text_fmt.format(injected_rec)
    assert "\n" not in rendered_injected
    assert "\r" not in rendered_injected
    assert "\\r\\n" in rendered_injected
    assert "\\x00" in rendered_injected

    root_logger = logging.getLogger()
    configure_logging("INFO", "json")
    count_after_first = len(root_logger.handlers)
    configure_logging("DEBUG", "text")
    count_after_second = len(root_logger.handlers)
    configure_logging("INFO", "json")
    assert count_after_first == count_after_second


def test_http_middleware_request_id_echo_generation_and_sanitization(
    client: TestClient,
) -> None:
    # 1. Auto-generated UUID4 when absent
    resp_auto = client.get("/api/health/live")
    assert resp_auto.status_code == 200
    auto_id = resp_auto.headers.get(REQUEST_ID_HEADER)
    assert auto_id is not None
    assert _is_valid_uuid4(auto_id)

    # 2. Client-supplied valid X-Request-ID echoed verbatim
    custom_id = f"client-trace-{uuid4().hex[:12]}"
    resp_echo = client.get("/api/health/live", headers={REQUEST_ID_HEADER: custom_id})
    assert resp_echo.status_code == 200
    assert resp_echo.headers.get(REQUEST_ID_HEADER) == custom_id

    # 3. Invalid / CRLF-injection X-Request-ID sanitized/replaced with safe UUID4
    resp_bad = client.get(
        "/api/health/live",
        headers={REQUEST_ID_HEADER: "evil;drop table$bad"},
    )
    assert resp_bad.status_code == 200
    sanitized_id = resp_bad.headers.get(REQUEST_ID_HEADER)
    assert sanitized_id is not None
    assert sanitized_id != "evil;drop table$bad"
    assert _is_valid_uuid4(sanitized_id)


def test_error_responses_include_request_id_header_and_json_body(client: TestClient) -> None:
    # 404
    req_404 = f"err-404-{uuid4().hex[:8]}"
    r404 = client.get(
        "/api/public/products/DOES-NOT-EXIST-999",
        headers={"X-Company-Slug": "kuro-group", REQUEST_ID_HEADER: req_404},
    )
    assert r404.status_code == 404
    assert r404.headers.get(REQUEST_ID_HEADER) == req_404
    assert r404.json()["request_id"] == req_404
    assert "detail" in r404.json()

    # 403
    req_403 = f"err-403-{uuid4().hex[:8]}"
    owner_tok = login_as(client, "owner@kuro.dev")
    r403 = client.get(
        "/api/admin/products",
        headers={
            "Authorization": f"Bearer {owner_tok}",
            "X-Company-Slug": "volt-labs",
            REQUEST_ID_HEADER: req_403,
        },
    )
    assert r403.status_code == 403
    assert r403.headers.get(REQUEST_ID_HEADER) == req_403
    assert r403.json()["request_id"] == req_403
    assert "detail" in r403.json()

    # 422 validation error
    req_422 = f"err-422-{uuid4().hex[:8]}"
    r422 = client.post(
        "/api/auth/login",
        json={"email": "only-email-missing-password"},
        headers={REQUEST_ID_HEADER: req_422},
    )
    assert r422.status_code == 422
    assert r422.headers.get(REQUEST_ID_HEADER) == req_422
    assert r422.json()["request_id"] == req_422
    assert isinstance(r422.json()["detail"], list)

    # 500 unhandled exception on isolated app (cross-origin checks CORS + security + trace)
    isolated_app = create_app()

    @isolated_app.get("/api/_test/boom")
    def _boom_route() -> dict[str, str]:
        raise RuntimeError("boom-secret-internal")

    req_500 = f"err-500-{uuid4().hex[:8]}"
    with TestClient(isolated_app, raise_server_exceptions=False) as isolated_client:
        r500 = isolated_client.get(
            "/api/_test/boom",
            headers={
                "Origin": "http://kuro-group.localhost:3000",
                REQUEST_ID_HEADER: req_500,
            },
        )
    assert r500.status_code == 500
    assert r500.headers.get(REQUEST_ID_HEADER) == req_500
    assert r500.headers.get("access-control-allow-origin") == "http://kuro-group.localhost:3000"
    assert "x-request-id" in r500.headers.get("access-control-expose-headers", "").lower()
    assert r500.headers.get("x-content-type-options") == "nosniff"
    assert r500.json() == {"detail": "Internal server error", "request_id": req_500}
    assert "boom-secret-internal" not in r500.text

    # 413 oversized body includes X-Request-ID header and request_id in JSON body
    req_413 = f"err-413-{uuid4().hex[:8]}"
    r413 = client.post(
        "/api/auth/login",
        content=b"x" * (2_097_152 + 128),
        headers={
            "Content-Type": "application/json",
            REQUEST_ID_HEADER: req_413,
        },
    )
    assert r413.status_code == 413
    assert r413.headers.get(REQUEST_ID_HEADER) == req_413
    assert r413.json()["request_id"] == req_413
    assert "detail" in r413.json()


def test_cors_exposes_request_id_without_allowing_browser_forged_header(
    client: TestClient,
) -> None:
    preflight = client.options(
        "/api/portal",
        headers={
            "Origin": "http://kuro-group.localhost:3000",
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "Authorization, X-Company-Slug",
        },
    )
    assert preflight.status_code == 200, preflight.text
    allowed = preflight.headers.get("access-control-allow-headers", "").lower()
    assert "x-request-id" not in allowed

    actual = client.get(
        "/api/health/live",
        headers={"Origin": "http://kuro-group.localhost:3000"},
    )
    assert actual.status_code == 200
    exposed = actual.headers.get("access-control-expose-headers", "").lower()
    assert "x-request-id" in exposed


def test_gateway_owned_request_id_priority_and_untrusted_peer_fail_closed(
    client: TestClient,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Peer allowlist validation (exact IP, CIDR, testclient, wildcard, fail-closed)
    default_spec = "127.0.0.1,::1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,testclient"
    assert _is_trusted_gateway_peer({"client": ("127.0.0.1", 1234)}, default_spec) is True
    assert _is_trusted_gateway_peer({"client": ("::1", 1234)}, default_spec) is True
    assert _is_trusted_gateway_peer({"client": ("10.24.0.9", 1234)}, default_spec) is True
    assert _is_trusted_gateway_peer({"client": ("testclient", 50000)}, default_spec) is True
    assert _is_trusted_gateway_peer({"client": ("203.0.113.50", 443)}, default_spec) is False
    assert _is_trusted_gateway_peer({"client": None}, default_spec) is False
    assert _is_trusted_gateway_peer({}, default_spec) is False
    assert _is_trusted_gateway_peer({"client": ("203.0.113.50", 443)}, "*") is True

    # 2. Gateway header priority order from trusted peer:
    #    X-Request-ID > X-Correlation-ID > CF-Ray > X-Amzn-Trace-Id
    with caplog.at_level(logging.INFO, logger="app.http.access"):
        r_prio = client.get(
            "/api/health/live",
            headers={
                "X-Request-ID": "gw-primary-01",
                "X-Correlation-ID": "gw-corr-02",
                "CF-Ray": "8f1a2b3c4d5e6f7a-SIN",
            },
        )
        assert r_prio.headers[REQUEST_ID_HEADER] == "gw-primary-01"

        r_corr = client.get(
            "/api/health/live",
            headers={"X-Correlation-ID": "gw-corr-only-02", "CF-Ray": "8f1a2b3c-SIN"},
        )
        assert r_corr.headers[REQUEST_ID_HEADER] == "gw-corr-only-02"

        r_cf = client.get(
            "/api/health/live",
            headers={"CF-Ray": "8f1a2b3c4d5e6f7a-SIN"},
        )
        assert r_cf.headers[REQUEST_ID_HEADER] == "8f1a2b3c4d5e6f7a-SIN"

        r_amzn = client.get(
            "/api/health/live",
            headers={
                "X-Amzn-Trace-Id": "Root=1-67890abc-1234567890abcdef12345678;Self=1-00000000-00"
            },
        )
        assert r_amzn.headers[REQUEST_ID_HEADER] == "1-67890abc-1234567890abcdef12345678"

    gw_records = [r for r in caplog.records if getattr(r, "request_id", None) == "gw-primary-01"]
    assert gw_records
    assert getattr(gw_records[-1], "request_id_source", None) == "gateway"

    # 3. Direct ASGI check: untrusted peer IP 203.0.113.50 with spoofed X-Request-ID is IGNORED
    captured_states: list[dict[str, Any]] = []
    sent_messages: list[dict[str, Any]] = []

    async def _dummy_app(scope: dict[str, Any], _receive: Any, send: Any) -> None:
        captured_states.append(dict(scope.get("state", {})))
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    async def _dummy_receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def _capture_send(message: dict[str, Any]) -> None:
        sent_messages.append(dict(message))

    mw = RequestIdMiddleware(
        _dummy_app,
        trust_gateway_request_id=True,
        trusted_gateway_ips="10.0.0.0/8,127.0.0.1",
    )
    untrusted_scope: dict[str, Any] = {
        "type": "http",
        "method": "GET",
        "path": "/api/health/live",
        "client": ("203.0.113.50", 54321),
        "headers": [(b"x-request-id", b"spoofed-browser-id-999")],
    }
    asyncio.run(mw(untrusted_scope, _dummy_receive, _capture_send))
    assert len(captured_states) == 1
    assert captured_states[0]["request_id"] != "spoofed-browser-id-999"
    assert _is_valid_uuid4(captured_states[0]["request_id"])
    assert captured_states[0]["request_id_source"] == "generated"

    # 4. Untrusted WebSocket ?request_id= query param is NEVER accepted
    ws_states: list[dict[str, Any]] = []

    async def _dummy_ws(scope: dict[str, Any], _receive: Any, _send: Any) -> None:
        ws_states.append(dict(scope.get("state", {})))

    ws_mw = RequestIdMiddleware(_dummy_ws, trust_gateway_request_id=True, trusted_gateway_ips="*")
    ws_scope: dict[str, Any] = {
        "type": "websocket",
        "path": "/api/ws/tenant/kuro-group",
        "query_string": b"request_id=spoofed-ws-query-id",
        "client": ("127.0.0.1", 55555),
        "headers": [],
    }
    asyncio.run(ws_mw(ws_scope, _dummy_receive, _capture_send))
    assert ws_states[0]["request_id"] != "spoofed-ws-query-id"
    assert _is_valid_uuid4(ws_states[0]["request_id"])
    assert ws_states[0]["request_id_source"] == "generated"

    # 5. trust_gateway_request_id=False ignores even trusted peer headers
    monkeypatch.setattr(
        "app.shared_kernel.infrastructure.observability.middleware.get_settings",
        lambda: Settings(trust_gateway_request_id=False),
    )
    with caplog.at_level(logging.INFO, logger="app.http.access"):
        r_disabled = client.get(
            "/api/health/live",
            headers={REQUEST_ID_HEADER: "spoofed-when-disabled"},
        )
    assert r_disabled.status_code == 200
    gen_id = r_disabled.headers[REQUEST_ID_HEADER]
    assert gen_id != "spoofed-when-disabled"
    assert _is_valid_uuid4(gen_id)
    gen_records = [r for r in caplog.records if getattr(r, "request_id", None) == gen_id]
    assert gen_records
    assert getattr(gen_records[-1], "request_id_source", None) == "generated"


def test_end_to_end_request_id_persistence_filtering_and_trace_endpoint(
    client: TestClient,
) -> None:
    owner_token = login_as(client, "owner@kuro.dev")
    trace_id = f"trace-e2e-{uuid4().hex[:10]}"
    base_headers = {
        "Authorization": f"Bearer {owner_token}",
        "X-Company-Slug": "kuro-group",
    }
    traced_headers = {**base_headers, REQUEST_ID_HEADER: trace_id}

    # 1. Create an async export job under trace_id
    job_resp = client.post("/api/admin/jobs/export-orders", headers=traced_headers)
    assert job_resp.status_code == 202, job_resp.text
    assert job_resp.headers.get(REQUEST_ID_HEADER) == trace_id
    job_id = str(job_resp.json()["job_id"])

    # 2. Record audit log + outbox event under the same trace_id (simulating domain action)
    kuro_ctx = companies_public.get_company_by_slug("kuro-group")
    assert kuro_ctx is not None
    with bind_request_context(request_id=trace_id, company_slug="kuro-group"):
        audit_row = audit_public.record_audit_event(
            kuro_ctx,
            actor_email="owner@kuro.dev",
            actor_role="company_owner",
            action="order.trace_test",
            resource_type="order",
            resource_id=job_id,
            metadata={"source": "e2e_test"},
        )
        outbox_row = audit_public.enqueue_outbox_event(
            kuro_ctx,
            aggregate_type="order",
            aggregate_id=job_id,
            event_type="trace.test_event",
            payload={"job_id": job_id},
        )
        ledger_idem = f"idem-trace-{uuid4().hex[:12]}"
        ledger_row = payments_public.record_payment_ledger_entry(
            kuro_ctx,
            flow_type="order",
            reference_id=UUID(job_id),
            intent_id=f"pi_{job_id}",
            event_type="payment.succeeded",
            amount_cents=1500,
            idempotency_key=ledger_idem,
            status="captured",
        )
    assert audit_row["request_id"] == trace_id
    assert outbox_row["request_id"] == trace_id
    assert ledger_row["request_id"] == trace_id

    try:
        # 3. Filter audit logs by request_id (and by q)
        logs_resp = client.get(
            "/api/admin/audit/logs",
            params={"request_id": trace_id},
            headers=base_headers,
        )
        assert logs_resp.status_code == 200, logs_resp.text
        logs = logs_resp.json()
        assert any(
            item["id"] == audit_row["id"] and item["request_id"] == trace_id for item in logs
        )

        logs_q = client.get(
            "/api/admin/audit/logs",
            params={"q": trace_id},
            headers=base_headers,
        )
        assert logs_q.status_code == 200
        assert any(item["id"] == audit_row["id"] for item in logs_q.json())

        # 4. Filter outbox events by request_id
        outbox_resp = client.get(
            "/api/admin/audit/outbox",
            params={"request_id": trace_id},
            headers=base_headers,
        )
        assert outbox_resp.status_code == 200, outbox_resp.text
        outbox_items = outbox_resp.json()
        assert any(
            item["id"] == outbox_row["id"] and item["request_id"] == trace_id
            for item in outbox_items
        )

        # 5. Filter async jobs by request_id
        jobs_resp = client.get(
            "/api/admin/jobs",
            params={"request_id": trace_id},
            headers=base_headers,
        )
        assert jobs_resp.status_code == 200, jobs_resp.text
        job_items = jobs_resp.json()["jobs"]
        assert any(item["id"] == job_id and item["request_id"] == trace_id for item in job_items)

        # 6. Maintenance trace logs filtered by request_id
        maint_resp = client.get(
            "/api/admin/maintenance/trace/commerce/logs",
            params={"request_id": trace_id},
            headers=base_headers,
        )
        assert maint_resp.status_code == 200, maint_resp.text
        maint_body = maint_resp.json()
        assert any(
            item["id"] == audit_row["id"] and item["request_id"] == trace_id
            for item in maint_body["audit_logs"]
        )
        assert any(
            item["id"] == outbox_row["id"] and item["request_id"] == trace_id
            for item in maint_body["outbox_events"]
        )

        # 7. Cross-table trace endpoint GET /api/admin/audit/trace/{request_id}
        trace_resp = client.get(
            f"/api/admin/audit/trace/{trace_id}",
            headers=base_headers,
        )
        assert trace_resp.status_code == 200, trace_resp.text
        trace_body = trace_resp.json()
        assert trace_body["request_id"] == trace_id
        assert trace_body["company_slug"] == "kuro-group"
        assert trace_body["counts"]["audit_logs"] >= 1
        assert trace_body["counts"]["outbox_events"] >= 1
        assert trace_body["counts"]["async_jobs"] >= 1
        assert trace_body["counts"]["payment_ledger"] >= 1
        assert any(a["id"] == audit_row["id"] for a in trace_body["audit_logs"])
        assert any(o["id"] == outbox_row["id"] for o in trace_body["outbox_events"])
        assert any(j["id"] == job_id for j in trace_body["async_jobs"])
        assert any(p["id"] == ledger_row["id"] for p in trace_body["payment_ledger"])

        # 8. Invalid request_id returns 422
        bad_trace = client.get(
            "/api/admin/audit/trace/bad$id!invalid",
            headers=base_headers,
        )
        assert bad_trace.status_code == 422
        assert "request_id" in bad_trace.json()
    finally:
        with company_session(kuro_ctx) as conn:
            conn.execute(
                text("DELETE FROM audit_logs WHERE request_id = :rid"),
                {"rid": trace_id},
            )
            conn.execute(
                text("DELETE FROM outbox_events WHERE request_id = :rid"),
                {"rid": trace_id},
            )
            conn.execute(
                text("DELETE FROM payment_ledger WHERE request_id = :rid"),
                {"rid": trace_id},
            )
            conn.execute(
                text("DELETE FROM async_jobs WHERE id = :jid"),
                {"jid": UUID(job_id)},
            )


def test_outbox_relay_and_ws_hub_propagate_originating_request_id(
    client: TestClient,
) -> None:
    assert client.get("/api/health/live").status_code == 200
    kuro_ctx = companies_public.get_company_by_slug("kuro-group")
    assert kuro_ctx is not None

    origin_req_id = f"outbox-orig-{uuid4().hex[:10]}"
    observed_in_mail: list[str | None] = []

    class _CapturingMail:
        def send_email(self, to_email: str, subject: str, body_text: str) -> dict[str, Any]:
            observed_in_mail.append(get_request_id())
            return {"delivered": True, "to": to_email, "subject": subject}

    # Enqueue outbox event under origin_req_id with global auto-dispatch paused to prevent race
    dynamic_outbox_queue.pause_auto_dispatch()
    try:
        with bind_request_context(request_id=origin_req_id, company_slug="kuro-group"):
            ev = audit_public.enqueue_outbox_event(
                kuro_ctx,
                aggregate_type="order",
                aggregate_id=str(uuid4()),
                event_type="email.trace_relay_test",
                payload={
                    "to_email": "buyer@example.test",
                    "subject": "Trace test",
                    "body_text": "Body",
                },
            )

        try:
            # Relay from ambient None context — must re-bind originating event.request_id!
            assert get_request_id() is None
            res = audit_public.relay_outbox_events(
                kuro_ctx,
                max_batch=1,
                retry_backoff_seconds=0,
                target_event_id=str(ev["id"]),
                mail=_CapturingMail(),
            )
            assert res["relayed_count"] == 1
            assert observed_in_mail == [origin_req_id]

            # Test DynamicOutboxQueueManager + notification_hub propagation
            queue_req_id = f"queue-trace-{uuid4().hex[:10]}"
            observed_in_worker: list[str | None] = []

            def _fake_processor(company_slug: str, event_id: str | None) -> dict[str, int]:
                observed_in_worker.append(get_request_id())
                return {"relayed_count": 1, "failed_count": 0, "dead_lettered_count": 0}

            mgr = DynamicOutboxQueueManager(
                min_queues=1,
                max_queues=2,
                auto_dispatch_enabled=True,
                processor=_fake_processor,
            )
            mgr.start()
            try:
                with bind_request_context(request_id=queue_req_id, company_slug="kuro-group"):
                    mgr.enqueue("kuro-group", str(ev["id"]))
                assert mgr.wait_until_idle(timeout=3.0)
                metrics = mgr.get_metrics()
                assert metrics["total_relayed"] == 1
                assert metrics["total_failed"] == 0
            finally:
                mgr.stop()

            assert observed_in_worker == [queue_req_id]
            recent_notifs = notification_hub.list_notifications("tenant:kuro-group", limit=10)
            matched = [n for n in recent_notifs if n.get("request_id") == queue_req_id]
            assert matched, (
                f"Expected notification with request_id={queue_req_id}, got {recent_notifs}"
            )
            assert matched[0]["metadata"].get("request_id") == queue_req_id
        finally:
            with company_session(kuro_ctx) as conn:
                conn.execute(
                    text("DELETE FROM outbox_events WHERE id = :eid"),
                    {"eid": UUID(str(ev["id"]))},
                )
    finally:
        dynamic_outbox_queue.resume_auto_dispatch()


def test_alembic_0002_request_id_migrations_upgrade_and_downgrade(client: TestClient) -> None:
    assert client.get("/api/health/live").status_code == 200
    heads = list_alembic_heads()
    assert heads["control"] == "ctrl_0002"
    assert heads["company"] == "comp_0002"
    assert heads["module_async_jobs"] == "mod_async_jobs_0002"

    # Verify ctrl_0002 columns and indexes on public control-plane tables
    with admin_transaction() as conn:
        for tbl, idx in (
            ("payment_webhook_events", "idx_payment_webhook_events_request_id"),
            ("platform_idempotency_keys", "idx_platform_idempotency_keys_request_id"),
        ):
            col = conn.execute(
                text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_schema = 'public' AND table_name = :t "
                    "AND column_name = 'request_id'"
                ),
                {"t": tbl},
            ).scalar_one_or_none()
            assert col == "request_id", f"Missing request_id on public.{tbl}"
            idx_row = conn.execute(
                text(
                    "SELECT indexname FROM pg_indexes "
                    "WHERE schemaname = 'public' AND tablename = :t AND indexname = :idx"
                ),
                {"t": tbl, "idx": idx},
            ).scalar_one_or_none()
            assert idx_row == idx, f"Missing index {idx} on public.{tbl}"

    disposable = "company_reqid_mig_test"
    with owner_transaction() as conn:
        conn.execute(text(f"DROP SCHEMA IF EXISTS {disposable} CASCADE"))
    try:
        from app.shared_kernel.domain.constants import ModuleKey

        with owner_transaction() as conn:
            upgrade_company_core(conn, disposable)
            upgrade_company_module(conn, disposable, ModuleKey.ASYNC_JOBS)
            assert set(get_alembic_revisions(conn, disposable)) == {
                "comp_0002",
                "mod_async_jobs_0002",
            }
            for tbl in (
                "audit_logs",
                "outbox_events",
                "payment_ledger",
                "idempotency_keys",
                "async_jobs",
            ):
                col = conn.execute(
                    text(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_schema = :s AND table_name = :t "
                        "AND column_name = 'request_id'"
                    ),
                    {"s": disposable, "t": tbl},
                ).scalar_one_or_none()
                assert col == "request_id", f"Missing request_id on {disposable}.{tbl}"

            # Downgrade 0002 -> 0001 cleanly
            downgrade_schema(conn, "company", "mod_async_jobs_0001", schema_name=disposable)
            downgrade_schema(conn, "company", "comp_0001", schema_name=disposable)
            assert set(get_alembic_revisions(conn, disposable)) == {
                "comp_0001",
                "mod_async_jobs_0001",
            }
            col_after = conn.execute(
                text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_schema = :s AND table_name = 'audit_logs' "
                    "AND column_name = 'request_id'"
                ),
                {"s": disposable},
            ).scalar_one_or_none()
            assert col_after is None
    finally:
        with owner_transaction() as conn:
            conn.execute(text(f"DROP SCHEMA IF EXISTS {disposable} CASCADE"))


def test_access_log_captures_actor_and_tenant_from_sync_dependencies_and_notif_isolation(
    client: TestClient,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner_token = login_as(client, "owner@kuro.dev")
    trace_id = f"sync-dep-{uuid4().hex[:10]}"
    with caplog.at_level(logging.INFO, logger="app.http.access"):
        resp = client.get(
            "/api/admin/dashboard",
            headers={
                "Authorization": f"Bearer {owner_token}",
                "Origin": "http://kuro-group.localhost:3000",
                REQUEST_ID_HEADER: trace_id,
            },
        )
    assert resp.status_code == 200, resp.text
    access_records = [r for r in caplog.records if getattr(r, "request_id", None) == trace_id]
    assert access_records
    rec = access_records[-1]
    assert getattr(rec, "company_slug", None) == "kuro-group"
    assert getattr(rec, "actor_email", None) == "owner@kuro.dev"

    # Notification failure in outbox worker must NOT increment total_failed
    def _boom_publish(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("ws hub unavailable")

    monkeypatch.setattr(notification_hub, "publish_tenant", _boom_publish)
    mgr = DynamicOutboxQueueManager(
        min_queues=1,
        max_queues=1,
        auto_dispatch_enabled=True,
        processor=lambda _s, _e: {"relayed_count": 1, "failed_count": 0, "dead_lettered_count": 0},
    )
    mgr.start()
    try:
        mgr.enqueue("kuro-group", str(uuid4()))
        assert mgr.wait_until_idle(timeout=3.0)
        metrics = mgr.get_metrics()
        assert metrics["total_relayed"] == 1
        assert metrics["total_failed"] == 0
    finally:
        mgr.stop()
