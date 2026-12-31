from __future__ import annotations

import json
import multiprocessing
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.bootstrap.app_factory import create_app
from app.bootstrap.seed import bootstrap_and_seed
from app.shared_kernel.infrastructure.cache.redis_client import (
    clear_redis_client,
    get_redis_client,
    ping_redis,
)
from app.shared_kernel.infrastructure.cloud.factory import build_cloud_services
from app.shared_kernel.infrastructure.cloud.local_adapters import (
    LocalObjectStorageAdapter,
    LocalQueueAdapter,
)
from app.shared_kernel.infrastructure.cloud.redis_queue_adapter import RedisQueueAdapter
from app.shared_kernel.infrastructure.config import Settings, get_settings
from app.shared_kernel.infrastructure.db.migrations import run_all_migrations
from app.shared_kernel.infrastructure.db.session import owner_advisory_lock


def _mp_enqueue_worker(args: tuple[str, str, int, int]) -> list[str]:
    base_dir, lane, worker_idx, count = args
    adapter = LocalQueueAdapter(base_dir)
    ids: list[str] = []
    for seq in range(count):
        ids.append(adapter.enqueue(lane, {"proc": worker_idx, "seq": seq}))
    return ids


def _mp_ack_worker(args: tuple[str, str, list[str]]) -> int:
    base_dir, lane, handles = args
    adapter = LocalQueueAdapter(base_dir)
    for rh in handles:
        adapter.ack(lane, rh)
    return len(handles)


def _mp_storage_worker(args: tuple[str, str, int, int]) -> int:
    base_dir, key, worker_idx, iterations = args
    storage = LocalObjectStorageAdapter(base_dir)
    for seq in range(iterations):
        payload = json.dumps({"proc": worker_idx, "seq": seq, "pad": "x" * 1024}).encode("utf-8")
        storage.put_object("exports", key, payload, content_type="application/json")
        data = storage.get_object("exports", key)
        parsed = json.loads(data.decode("utf-8"))
        assert len(parsed["pad"]) == 1024
    return iterations


def test_local_queue_adapter_multiprocess_enqueue_and_ack_zero_loss(tmp_path: Path) -> None:
    """4 separate OS worker processes enqueue 100 messages concurrently with 0 lost updates."""
    lane = f"mp-lane-{uuid4().hex[:8]}"
    num_procs = 4
    per_proc = 25
    expected_total = num_procs * per_proc

    mp_ctx = multiprocessing.get_context("spawn")
    with ProcessPoolExecutor(max_workers=num_procs, mp_context=mp_ctx) as pool:
        results = list(
            pool.map(
                _mp_enqueue_worker,
                [(str(tmp_path), lane, idx, per_proc) for idx in range(num_procs)],
            )
        )

    enqueued_ids = [mid for batch in results for mid in batch]
    assert len(enqueued_ids) == expected_total
    assert len(set(enqueued_ids)) == expected_total

    queue_file = tmp_path / "_queues" / f"{lane}.json"
    raw_items = json.loads(queue_file.read_text(encoding="utf-8"))
    assert len(raw_items) == expected_total
    assert {item["message_id"] for item in raw_items} == set(enqueued_ids)

    # Split half the IDs across 4 OS processes for concurrent ack()
    to_ack = enqueued_ids[:50]
    to_keep = set(enqueued_ids[50:])
    chunks = [to_ack[i::num_procs] for i in range(num_procs)]

    with ProcessPoolExecutor(max_workers=num_procs, mp_context=mp_ctx) as pool:
        acked_counts = list(
            pool.map(_mp_ack_worker, [(str(tmp_path), lane, chunk) for chunk in chunks])
        )
    assert sum(acked_counts) == 50

    remaining = json.loads(queue_file.read_text(encoding="utf-8"))
    assert len(remaining) == len(to_keep)
    assert {item["message_id"] for item in remaining} == to_keep
    assert list((tmp_path / "_queues").glob("*.tmp")) == []


def test_local_object_storage_multiprocess_put_get_atomic(tmp_path: Path) -> None:
    """4 separate OS worker processes concurrently read/write the same object without corruption."""
    key = f"exports/mp-atomic-{uuid4().hex[:8]}.json"
    mp_ctx = multiprocessing.get_context("spawn")
    with ProcessPoolExecutor(max_workers=4, mp_context=mp_ctx) as pool:
        counts = list(
            pool.map(_mp_storage_worker, [(str(tmp_path), key, idx, 10) for idx in range(4)])
        )
    assert sum(counts) == 40
    storage = LocalObjectStorageAdapter(str(tmp_path))
    parsed = json.loads(storage.get_object("exports", key).decode("utf-8"))
    assert 0 <= parsed["proc"] < 4
    assert len(parsed["pad"]) == 1024


def test_owner_advisory_lock_blocking_waits_for_release() -> None:
    """Verify blocking=True waits until holder releases and then acquires cleanly."""
    lock_name = f"test:blocking-wait:{uuid4().hex[:8]}"
    events: list[str] = []
    pool = ThreadPoolExecutor(max_workers=1)
    try:
        with owner_advisory_lock(lock_name, blocking=True) as acquired1:
            assert acquired1 is True
            events.append("w1_start")

            def _waiter() -> bool:
                with owner_advisory_lock(lock_name, blocking=True) as acq:
                    events.append("w2_acquired")
                    return acq

            fut = pool.submit(_waiter)
            time.sleep(0.15)
            assert events == ["w1_start"]
            events.append("w1_end")

        assert fut.result(timeout=5.0) is True
        assert events == ["w1_start", "w1_end", "w2_acquired"]
    finally:
        pool.shutdown(wait=True)


def test_concurrent_bootstrap_and_migrations_no_tuple_race() -> None:
    """4 concurrent startup workers calling bootstrap_and_seed() & run_all_migrations() succeed."""
    with ThreadPoolExecutor(max_workers=4) as pool:
        futs = [pool.submit(bootstrap_and_seed) for _ in range(4)]
        for fut in futs:
            fut.result()

    with ThreadPoolExecutor(max_workers=4) as pool:
        mig_futs = [pool.submit(run_all_migrations) for _ in range(4)]
        results = [fut.result() for fut in mig_futs]
    assert all(res["migration_engine"] == "alembic" for res in results)


def test_lifespan_skips_bootstrap_when_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    """When BOOTSTRAP_ON_STARTUP=false, FastAPI lifespan must not invoke bootstrap_and_seed()."""
    monkeypatch.setenv("BOOTSTRAP_ON_STARTUP", "false")
    get_settings.cache_clear()
    try:
        with patch("app.bootstrap.app_factory.bootstrap_and_seed") as mock_bootstrap:
            app = create_app()
            with TestClient(app) as tc:
                resp = tc.get("/api/health/live")
                assert resp.status_code == 200
            mock_bootstrap.assert_not_called()
    finally:
        monkeypatch.delenv("BOOTSTRAP_ON_STARTUP", raising=False)
        get_settings.cache_clear()


def test_queue_backend_factory_validation_and_fail_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Factory validates QUEUE_BACKEND and fails closed if redis requested without REDIS_URL."""
    monkeypatch.delenv("REDIS_URL", raising=False)
    clear_redis_client()
    try:
        with pytest.raises(RuntimeError, match="QUEUE_BACKEND=redis requires REDIS_URL"):
            build_cloud_services(Settings(cloud_provider="local", queue_backend="redis"))

        with pytest.raises(ValueError, match="Unsupported QUEUE_BACKEND"):
            build_cloud_services(Settings(cloud_provider="local", queue_backend="kafka"))

        auto_services = build_cloud_services(Settings(cloud_provider="local", queue_backend="auto"))
        assert isinstance(auto_services.queue, LocalQueueAdapter)
    finally:
        clear_redis_client()


def test_redis_queue_adapter_contract_and_concurrency() -> None:
    """Verify RedisQueueAdapter peek, multi-tenant preservation, atomic ack, DLQ & concurrency."""
    if not ping_redis():
        pytest.skip("REDIS_URL not configured or unreachable in this test environment")

    client = get_redis_client()
    assert client is not None
    prefix = f"msb-test-{uuid4().hex[:8]}"
    lane = "relay-fast"
    adapter = RedisQueueAdapter(client, key_prefix=prefix)

    try:
        id_a = adapter.enqueue(lane, {"company_slug": "tenant-a", "job_id": "1"})
        id_b = adapter.enqueue(lane, {"company_slug": "tenant-b", "job_id": "2"})
        id_c = adapter.enqueue(lane, {"company_slug": "tenant-a", "job_id": "3"})

        # Peek does not drop messages belonging to another tenant
        peek1 = adapter.receive(lane, max_messages=10)
        assert [m.message_id for m in peek1] == [id_a, id_b, id_c]
        peek2 = adapter.receive(lane, max_messages=10)
        assert [m.message_id for m in peek2] == [id_a, id_b, id_c]

        # Ack tenant-a messages while preserving tenant-b
        adapter.ack(lane, id_a)
        adapter.ack(lane, id_c)
        remaining = adapter.receive(lane, max_messages=10)
        assert [m.message_id for m in remaining] == [id_b]
        adapter.ack(lane, id_b)
        assert adapter.receive(lane, max_messages=10) == []

        # DLQ flow
        dlq_id = adapter.send_to_dlq(lane, {"job_id": "bad"}, reason="boom")
        dlq_items = adapter.list_dlq(lane)
        assert len(dlq_items) == 1
        assert dlq_items[0]["message_id"] == dlq_id
        assert dlq_items[0]["reason"] == "boom"

        # 8 concurrent threads enqueue 40 messages and ack 20
        def _enq(idx: int) -> list[str]:
            return [adapter.enqueue(lane, {"w": idx, "s": s}) for s in range(5)]

        with ThreadPoolExecutor(max_workers=8) as pool:
            batches = list(pool.map(_enq, range(8)))
        all_ids = [mid for batch in batches for mid in batch]
        assert len(all_ids) == 40
        assert len(adapter.receive(lane, max_messages=100)) == 40

        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(lambda rh: adapter.ack(lane, rh), all_ids[:20]))

        left = adapter.receive(lane, max_messages=100)
        assert {m.message_id for m in left} == set(all_ids[20:])
        # Verify factory wires RedisQueueAdapter for both queue_backend="redis" and "auto"
        cfg_redis = build_cloud_services(
            Settings(
                cloud_provider="local",
                queue_backend="redis",
                redis_url=get_settings().redis_url,
                redis_key_prefix=prefix,
            )
        )
        assert isinstance(cfg_redis.queue, RedisQueueAdapter)
        cfg_auto = build_cloud_services(
            Settings(
                cloud_provider="local",
                queue_backend="auto",
                redis_url=get_settings().redis_url,
                redis_key_prefix=prefix,
            )
        )
        assert isinstance(cfg_auto.queue, RedisQueueAdapter)
    finally:
        for key in client.scan_iter(match=f"{prefix}:*"):
            client.delete(key)
