from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import psycopg.errors
import pytest
from fastapi.testclient import TestClient
from scripts.check_architecture import scan_file
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.pool import QueuePool

from app.platform.companies.public import get_company_by_slug
from app.shared_kernel.infrastructure.cloud.local_adapters import (
    LocalObjectStorageAdapter,
    LocalQueueAdapter,
)
from app.shared_kernel.infrastructure.config import get_settings
from app.shared_kernel.infrastructure.db import engine as db_engine
from app.shared_kernel.infrastructure.db.session import (
    company_read_only_session,
    control_read_session,
    owner_company_read_session,
)


def test_local_queue_adapter_concurrent_enqueue_and_ack_no_lost_updates(tmp_path: Path) -> None:
    """16 threads concurrently enqueue 64 messages across multiple adapter instances with 0 loss."""
    lane = f"stress-{uuid4().hex[:8]}"
    total_threads = 16
    per_thread = 4
    expected_total = total_threads * per_thread

    def _enqueue_worker(worker_idx: int) -> list[str]:
        adapter = LocalQueueAdapter(str(tmp_path))
        ids: list[str] = []
        for seq in range(per_thread):
            msg_id = adapter.enqueue(lane, {"worker": worker_idx, "seq": seq})
            ids.append(msg_id)
        return ids

    with ThreadPoolExecutor(max_workers=total_threads) as pool:
        futures = [pool.submit(_enqueue_worker, i) for i in range(total_threads)]
        enqueued_ids = [mid for fut in futures for mid in fut.result()]

    assert len(enqueued_ids) == expected_total
    assert len(set(enqueued_ids)) == expected_total

    queue_file = tmp_path / "_queues" / f"{lane}.json"
    assert queue_file.exists()
    raw_items = json.loads(queue_file.read_text(encoding="utf-8"))
    assert len(raw_items) == expected_total
    assert {item["message_id"] for item in raw_items} == set(enqueued_ids)

    # Concurrent receive + ack across 16 threads — each thread acks its own partition of IDs
    half = expected_total // 2
    ids_to_ack = enqueued_ids[:half]
    ids_to_keep = set(enqueued_ids[half:])

    def _ack_worker(receipt_handle: str) -> None:
        adapter = LocalQueueAdapter(str(tmp_path))
        _ = adapter.receive(lane, max_messages=5)
        adapter.ack(lane, receipt_handle)

    with ThreadPoolExecutor(max_workers=total_threads) as pool:
        ack_futures = [pool.submit(_ack_worker, rh) for rh in ids_to_ack]
        for fut in ack_futures:
            fut.result()

    remaining_items = json.loads(queue_file.read_text(encoding="utf-8"))
    assert len(remaining_items) == len(ids_to_keep)
    assert {item["message_id"] for item in remaining_items} == ids_to_keep
    # Ensure no leftover temp files remain
    leftover_tmps = list((tmp_path / "_queues").glob("*.tmp"))
    assert leftover_tmps == []


def test_local_object_storage_concurrent_put_object_is_atomic(tmp_path: Path) -> None:
    storage = LocalObjectStorageAdapter(str(tmp_path))
    key = f"exports/concurrent-{uuid4().hex[:8]}.json"
    payloads = [
        json.dumps({"writer": idx, "blob": "x" * 2048}).encode("utf-8") for idx in range(16)
    ]

    with ThreadPoolExecutor(max_workers=16) as pool:
        futs = [
            pool.submit(storage.put_object, "exports", key, body, "application/json")
            for body in payloads
        ]
        for fut in futs:
            fut.result()

    final_bytes = storage.get_object("exports", key)
    parsed = json.loads(final_bytes.decode("utf-8"))
    assert 0 <= parsed["writer"] < 16
    assert len(parsed["blob"]) == 2048


def test_control_read_session_forbids_writes_fail_closed(client: TestClient) -> None:
    _ = client
    with control_read_session() as conn:
        tx_ro = str(
            conn.execute(text("SELECT current_setting('transaction_read_only')")).scalar_one()
        )
        assert tx_ro.lower() == "on"
        with pytest.raises(DBAPIError) as exc_info:
            conn.execute(
                text(
                    "INSERT INTO plans (code, name, monthly_price_cents, max_branches) "
                    "VALUES (:code, 'RO Test', 0, 1)"
                ),
                {"code": f"ro-test-{uuid4().hex[:8]}"},
            )
        assert isinstance(exc_info.value.orig, psycopg.errors.ReadOnlySqlTransaction)


def test_company_read_only_and_owner_read_sessions_forbid_writes_fail_closed(
    client: TestClient,
) -> None:
    _ = client
    ctx = get_company_by_slug("kuro-group")
    assert ctx is not None

    with company_read_only_session(ctx) as conn:
        tx_ro = str(
            conn.execute(text("SELECT current_setting('transaction_read_only')")).scalar_one()
        )
        assert tx_ro.lower() == "on"
        with pytest.raises(DBAPIError) as exc_info:
            conn.execute(
                text(
                    "INSERT INTO branches (id, company_id, code, name) "
                    "VALUES (:id, :cid, :code, 'RO Blocked')"
                ),
                {"id": uuid4(), "cid": ctx.company_id, "code": f"RO-{uuid4().hex[:4]}"},
            )
        assert isinstance(exc_info.value.orig, psycopg.errors.ReadOnlySqlTransaction)

    with owner_company_read_session(ctx) as conn:
        tx_ro = str(
            conn.execute(text("SELECT current_setting('transaction_read_only')")).scalar_one()
        )
        assert tx_ro.lower() == "on"
        with pytest.raises(DBAPIError) as exc_info:
            conn.execute(
                text(
                    "INSERT INTO branches (id, company_id, code, name) "
                    "VALUES (:id, :cid, :code, 'Owner RO Blocked')"
                ),
                {"id": uuid4(), "cid": ctx.company_id, "code": f"ORO-{uuid4().hex[:4]}"},
            )
        assert isinstance(exc_info.value.orig, psycopg.errors.ReadOnlySqlTransaction)


def test_read_engines_fallback_to_primary_and_build_distinct_replica_when_configured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    try:
        # Unset replica URLs -> read engines reuse primary engines
        monkeypatch.delenv("APP_READ_DATABASE_URL", raising=False)
        monkeypatch.delenv("OWNER_READ_DATABASE_URL", raising=False)
        db_engine.clear_engine_caches()

        settings = get_settings()
        assert settings.db_pool_size == 15
        assert settings.db_max_overflow == 25
        assert settings.db_read_pool_size == 20
        assert settings.db_read_max_overflow == 30

        app_write = db_engine.get_app_engine()
        app_read = db_engine.get_app_read_engine()
        owner_write = db_engine.get_owner_engine()
        owner_read = db_engine.get_owner_read_engine()

        assert app_read is app_write
        assert owner_read is owner_write
        assert isinstance(app_write.pool, QueuePool)
        assert app_write.pool.size() == 15

        metrics_no_replica = db_engine.get_pool_metrics()
        assert metrics_no_replica["app_write"]["pool_size"] == 15
        assert metrics_no_replica["app_write"]["max_overflow"] == 25
        assert metrics_no_replica["app_write"]["replica_enabled"] is False
        assert metrics_no_replica["app_read"]["replica_enabled"] is False
        assert metrics_no_replica["owner_read"]["replica_enabled"] is False
        assert "admin" in metrics_no_replica

        # Configure distinct read replica URLs -> dedicated read engines with read pool sizes
        app_replica_url = f"{settings.app_database_url}?application_name=msb_app_read_test"
        owner_replica_url = f"{settings.owner_database_url}?application_name=msb_owner_read_test"
        monkeypatch.setenv("APP_READ_DATABASE_URL", app_replica_url)
        monkeypatch.setenv("OWNER_READ_DATABASE_URL", owner_replica_url)
        db_engine.clear_engine_caches()

        app_write_2 = db_engine.get_app_engine()
        app_read_2 = db_engine.get_app_read_engine()
        owner_write_2 = db_engine.get_owner_engine()
        owner_read_2 = db_engine.get_owner_read_engine()

        assert app_read_2 is not app_write_2
        assert owner_read_2 is not owner_write_2
        assert isinstance(app_read_2.pool, QueuePool)
        assert app_read_2.pool.size() == 20

        metrics_with_replica = db_engine.get_pool_metrics()
        assert metrics_with_replica["app_read"]["pool_size"] == 20
        assert metrics_with_replica["app_read"]["max_overflow"] == 30
        assert metrics_with_replica["app_read"]["replica_enabled"] is True
        assert metrics_with_replica["owner_read"]["replica_enabled"] is True
    finally:
        monkeypatch.delenv("APP_READ_DATABASE_URL", raising=False)
        monkeypatch.delenv("OWNER_READ_DATABASE_URL", raising=False)
        db_engine.clear_engine_caches()


def test_health_ready_exposes_db_pool_metrics(client: TestClient) -> None:
    resp = client.get("/api/health/ready")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "ready"
    assert body["database"] == "ok"
    assert isinstance(body["db_replica_configured"], bool)
    pools = body["db_pools"]
    for key in ("app_write", "app_read", "owner_write", "owner_read", "admin"):
        assert key in pools
        for metric_key in ("pool_size", "checked_in", "checked_out", "overflow", "replica_enabled"):
            assert metric_key in pools[key]


def test_architecture_guard_rejects_control_read_session_outside_repositories(
    tmp_path: Path,
) -> None:
    router_file = tmp_path / "router.py"
    router_file.write_text(
        "from fastapi import APIRouter\n"
        "from app.shared_kernel.infrastructure.db.session import control_read_session\n"
        "router = APIRouter()\n"
        "def bad() -> None:\n"
        "    with control_read_session():\n"
        "        pass\n",
        encoding="utf-8",
    )
    router_violations = scan_file(router_file, "app/modules/demo/presentation/router.py")
    assert any(
        v.rule == "ARCH103" and "control_read_session" in v.message for v in router_violations
    )

    service_file = tmp_path / "service.py"
    service_file.write_text(
        "from app.shared_kernel.infrastructure.db.session import control_read_session\n"
        "class DemoService:\n"
        "    def bad(self) -> None:\n"
        "        with control_read_session():\n"
        "            pass\n",
        encoding="utf-8",
    )
    service_violations = scan_file(service_file, "app/modules/demo/application/service.py")
    assert any(
        v.rule == "ARCH503" and "control_read_session" in v.message for v in service_violations
    )
