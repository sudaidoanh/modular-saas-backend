from __future__ import annotations

import json
import multiprocessing
import threading
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path
from typing import Any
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
    _interprocess_file_lock,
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

    # Verify DLQ round-trip on LocalQueueAdapter
    adapter = LocalQueueAdapter(str(tmp_path))
    dlq_id = adapter.send_to_dlq(lane, {"job": "broken"}, reason="parse-error")
    dlq_entries = adapter.list_dlq(lane)
    assert len(dlq_entries) == 1
    assert dlq_entries[0]["message_id"] == dlq_id
    assert dlq_entries[0]["reason"] == "parse-error"


def test_local_object_storage_multiprocess_put_get_and_lock_isolation(tmp_path: Path) -> None:
    """4 OS processes safely share an object key AND '.lock' user keys never collide with locks."""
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

    # Writing a user key literally ending in '.lock' must not collide with the reserved _locks dir
    storage.put_object("exports", "report.csv", b"col1,col2\n1,2\n")
    storage.put_object("exports", "report.csv.lock", b"user-lock-payload")
    assert storage.get_object("exports", "report.csv") == b"col1,col2\n1,2\n"
    assert storage.get_object("exports", "report.csv.lock") == b"user-lock-payload"


def test_interprocess_file_lock_is_reentrant_on_same_thread(tmp_path: Path) -> None:
    """Nested acquisition on the same thread must not self-deadlock."""
    lock_dir = tmp_path / "_locks"
    target = tmp_path / "data.json"
    entered_nested = False
    with (
        _interprocess_file_lock(lock_dir, target, timeout_seconds=1.0),
        _interprocess_file_lock(lock_dir, target, timeout_seconds=1.0),
    ):
        entered_nested = True
    assert entered_nested is True


def test_owner_advisory_lock_blocking_reentrant_and_timeout() -> None:
    """Verify blocking=True waits for release, supports same-thread re-entrancy, and times out."""
    lock_name = f"test:blocking-wait:{uuid4().hex[:8]}"
    events: list[str] = []
    waiter_started = threading.Event()
    pool = ThreadPoolExecutor(max_workers=2)
    try:
        with owner_advisory_lock(
            lock_name, blocking=True, timeout_seconds=5.0, reentrant=True
        ) as acquired1:
            assert acquired1 is True
            # Non-reentrant non-blocking check still detects contention (matches worker CLI tests)
            with owner_advisory_lock(lock_name, blocking=False) as contended:
                assert contended is False
            # Explicit reentrant=True acquisition on same thread succeeds without self-deadlock
            with owner_advisory_lock(
                lock_name, blocking=True, timeout_seconds=1.0, reentrant=True
            ) as nested:
                assert nested is True
            events.append("w1_start")

            # Another thread with a short timeout raises TimeoutError while held
            def _short_timeout() -> None:
                with owner_advisory_lock(lock_name, blocking=True, timeout_seconds=0.05):
                    pass

            with pytest.raises(TimeoutError):
                pool.submit(_short_timeout).result(timeout=5.0)

            def _waiter() -> bool:
                waiter_started.set()
                with owner_advisory_lock(lock_name, blocking=True, timeout_seconds=5.0) as acq:
                    events.append("w2_acquired")
                    return acq

            fut = pool.submit(_waiter)
            assert waiter_started.wait(timeout=2.0)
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


def test_lifespan_respects_bootstrap_on_startup_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    """BOOTSTRAP_ON_STARTUP=false skips bootstrap_and_seed(); true invokes it once."""
    monkeypatch.setenv("BOOTSTRAP_ON_STARTUP", "false")
    get_settings.cache_clear()
    try:
        with patch("app.bootstrap.app_factory.bootstrap_and_seed") as mock_bootstrap:
            app = create_app()
            with TestClient(app) as tc:
                assert tc.get("/api/health/live").status_code == 200
            mock_bootstrap.assert_not_called()

        monkeypatch.setenv("BOOTSTRAP_ON_STARTUP", "true")
        get_settings.cache_clear()
        with patch("app.bootstrap.app_factory.bootstrap_and_seed") as mock_bootstrap:
            app = create_app()
            with TestClient(app) as tc:
                assert tc.get("/api/health/live").status_code == 200
            mock_bootstrap.assert_called_once()
    finally:
        get_settings.cache_clear()


def test_queue_backend_factory_respects_explicit_settings_and_reachability(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Factory honors explicit cfg.redis_url (never leaks global REDIS_URL) and fails safe."""
    monkeypatch.setenv("REDIS_URL", "redis://127.0.0.1:6380/0")
    clear_redis_client()
    try:
        # Explicit Settings with redis_url=None must NOT silently inherit global REDIS_URL
        with pytest.raises(RuntimeError, match="QUEUE_BACKEND=redis requires REDIS_URL"):
            build_cloud_services(
                Settings(cloud_provider="local", queue_backend="redis", redis_url=None)
            )

        auto_no_url = build_cloud_services(
            Settings(cloud_provider="local", queue_backend="auto", redis_url=None)
        )
        assert isinstance(auto_no_url.queue, LocalQueueAdapter)

        # Unreachable Redis URL: 'redis' fails closed, 'auto' falls back to LocalQueueAdapter
        unreachable = Settings(
            cloud_provider="local",
            queue_backend="redis",
            redis_url="redis://127.0.0.1:1/0",
            redis_socket_timeout_seconds=0.1,
        )
        with pytest.raises(RuntimeError, match="reachable Redis server"):
            build_cloud_services(unreachable)

        auto_unreachable = Settings(
            cloud_provider="local",
            queue_backend="auto",
            redis_url="redis://127.0.0.1:1/0",
            redis_socket_timeout_seconds=0.1,
        )
        assert isinstance(build_cloud_services(auto_unreachable).queue, LocalQueueAdapter)

        with pytest.raises(ValueError, match="Unsupported QUEUE_BACKEND"):
            build_cloud_services(Settings(cloud_provider="local", queue_backend="kafka"))
    finally:
        clear_redis_client()


class _FakeRedisForQueue:
    """In-memory Redis stub exercising RedisQueueAdapter even when live Redis is unavailable."""

    def __init__(self) -> None:
        self.lists: dict[str, list[str]] = {}
        self.hashes: dict[str, dict[str, str]] = {}
        self.seen_key_pairs: list[tuple[str, ...]] = []

    def register_script(self, script: str) -> Any:
        def _exec(*, keys: list[str], args: list[Any]) -> Any:
            self.seen_key_pairs.append(tuple(keys))
            if "RPUSH" in script:
                ids_key, payloads_key = keys
                msg_id, envelope = str(args[0]), str(args[1])
                self.hashes.setdefault(payloads_key, {})[msg_id] = envelope
                self.lists.setdefault(ids_key, []).append(msg_id)
                return 1
            if "LRANGE" in script:
                ids_key, payloads_key = keys
                limit = int(args[0])
                if limit <= 0:
                    return []
                ids = self.lists.get(ids_key, [])[:limit]
                h = self.hashes.get(payloads_key, {})
                return [h[i] for i in ids if i in h]
            if "LREM" in script:
                ids_key, payloads_key = keys
                handle = str(args[0])
                lst = self.lists.get(ids_key, [])
                if handle in lst:
                    lst.remove(handle)
                self.hashes.get(payloads_key, {}).pop(handle, None)
                return 1
            raise AssertionError(f"Unexpected Lua script: {script}")

        return _exec

    def rpush(self, key: str, value: str) -> int:
        self.lists.setdefault(key, []).append(value)
        return len(self.lists[key])

    def lrange(self, key: str, start: int, end: int) -> list[str]:
        lst = self.lists.get(key, [])
        return lst[start:] if end == -1 else lst[start : end + 1]


def test_redis_queue_adapter_unit_cluster_hashtags_and_contract() -> None:
    """Runs without live Redis: proves Cluster hash tags `{lane}` and full QueuePort contract."""
    fake = _FakeRedisForQueue()
    adapter = RedisQueueAdapter(fake, key_prefix="msb-unit")  # type: ignore[arg-type]

    m1 = adapter.enqueue("relay-fast", {"company_slug": "a", "seq": 1})
    m2 = adapter.enqueue("relay-fast", {"company_slug": "b", "seq": 2})

    # Every multi-key Lua call must share the exact same Redis Cluster hash tag '{relay-fast}'
    assert fake.seen_key_pairs
    for pair in fake.seen_key_pairs:
        assert all("{relay-fast}" in k for k in pair)

    msgs = adapter.receive("relay-fast", max_messages=10)
    assert [m.message_id for m in msgs] == [m1, m2]
    assert adapter.receive("relay-fast", max_messages=0) == []

    adapter.ack("relay-fast", m1)
    remaining = adapter.receive("relay-fast", max_messages=10)
    assert [m.message_id for m in remaining] == [m2]

    dlq_id = adapter.send_to_dlq("relay-fast", {"seq": 99}, reason="unit-fail")
    dlq = adapter.list_dlq("relay-fast")
    assert len(dlq) == 1 and dlq[0]["message_id"] == dlq_id


def test_redis_queue_adapter_live_contract_and_concurrency() -> None:
    """Live Redis test verifying chunked Lua scripts, multi-tenant peek, ack, DLQ & concurrency."""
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

        peek1 = adapter.receive(lane, max_messages=10)
        assert [m.message_id for m in peek1] == [id_a, id_b, id_c]
        peek2 = adapter.receive(lane, max_messages=10)
        assert [m.message_id for m in peek2] == [id_a, id_b, id_c]

        adapter.ack(lane, id_a)
        adapter.ack(lane, id_c)
        assert [m.message_id for m in adapter.receive(lane, max_messages=10)] == [id_b]
        adapter.ack(lane, id_b)
        assert adapter.receive(lane, max_messages=10) == []

        dlq_id = adapter.send_to_dlq(lane, {"job_id": "bad"}, reason="boom")
        dlq_items = adapter.list_dlq(lane)
        assert len(dlq_items) == 1
        assert dlq_items[0]["message_id"] == dlq_id
        assert dlq_items[0]["reason"] == "boom"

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
