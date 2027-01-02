from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import os
import sys
import threading
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from app.shared_kernel.domain.constants import CloudProviderKind
from app.shared_kernel.domain.ports import QueueMessage, StoredObject

_PATH_LOCKS_GUARD = threading.Lock()
_PATH_LOCKS: dict[str, threading.RLock] = {}
_THREAD_HELD_LOCKS = threading.local()
_FILE_LOCK_TIMEOUT_SECONDS = 30.0


def _lock_for_path(path: Path) -> threading.RLock:
    key = str(path.resolve())
    with _PATH_LOCKS_GUARD:
        lock = _PATH_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _PATH_LOCKS[key] = lock
        return lock


def _lock_file_path(lock_dir: Path, target: Path) -> Path:
    """Derive a collision-free lock file path inside a reserved ``_locks`` directory."""
    lock_dir.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(str(target.resolve()).encode("utf-8")).hexdigest()[:32]
    return lock_dir / f"{digest}.lock"


def _held_lock_counts() -> dict[str, int]:
    counts: dict[str, int] | None = getattr(_THREAD_HELD_LOCKS, "counts", None)
    if counts is None:
        counts = {}
        _THREAD_HELD_LOCKS.counts = counts
    return counts


@contextlib.contextmanager
def _interprocess_file_lock(
    lock_dir: Path,
    target: Path,
    timeout_seconds: float = _FILE_LOCK_TIMEOUT_SECONDS,
) -> Iterator[None]:
    """Re-entrant thread + OS inter-process exclusive lock backed by a reserved lock file.

    Stores lock files in ``lock_dir`` using a SHA-256 hash of ``target`` so user object keys
    ending in ``.lock`` can never collide with lock files, and ``os.replace(tmp, target)``
    never swaps the locked inode on POSIX or triggers ``PermissionError`` on Windows.
    """
    lock_path = _lock_file_path(lock_dir, target)
    lock_key = str(lock_path.resolve())
    counts = _held_lock_counts()

    with _lock_for_path(lock_path):
        depth = counts.get(lock_key, 0)
        if depth > 0:
            counts[lock_key] = depth + 1
            try:
                yield
            finally:
                counts[lock_key] = depth
            return

        with open(lock_path, "a+b") as fh:
            if sys.platform == "win32":
                import msvcrt

                fh.seek(0, os.SEEK_END)
                if fh.tell() == 0:
                    fh.seek(0)
                    fh.write(b"0")
                    fh.flush()
                deadline = time.monotonic() + timeout_seconds
                while True:
                    try:
                        fh.seek(0)
                        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                        break
                    except OSError as exc:
                        if exc.errno not in (errno.EACCES, errno.EDEADLK):
                            raise
                        if time.monotonic() >= deadline:
                            raise TimeoutError(
                                f"Timed out waiting for inter-process file lock on {lock_path}"
                            ) from exc
                        time.sleep(0.005)
                counts[lock_key] = 1
                try:
                    yield
                finally:
                    counts.pop(lock_key, None)
                    with contextlib.suppress(OSError):
                        fh.seek(0)
                        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                deadline = time.monotonic() + timeout_seconds
                while True:
                    try:
                        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except BlockingIOError as exc:
                        if time.monotonic() >= deadline:
                            raise TimeoutError(
                                f"Timed out waiting for inter-process file lock on {lock_path}"
                            ) from exc
                        time.sleep(0.005)
                counts[lock_key] = 1
                try:
                    yield
                finally:
                    counts.pop(lock_key, None)
                    with contextlib.suppress(OSError):
                        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def _atomic_write_bytes(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.with_name(f".{target.name}.{uuid4().hex}.tmp")
    try:
        with open(tmp_path, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        for attempt in range(5):
            try:
                os.replace(tmp_path, target)
                break
            except PermissionError:
                if attempt == 4:
                    raise
                time.sleep(0.01)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp_path.unlink(missing_ok=True)
        raise


class LocalObjectStorageAdapter:
    provider_name = CloudProviderKind.LOCAL.value

    def __init__(self, base_dir: str) -> None:
        self.base_path = Path(base_dir)
        self.base_path.mkdir(parents=True, exist_ok=True)
        self._lock_dir = self.base_path / "_locks"

    def _resolve(self, bucket_kind: str, key: str) -> Path:
        safe_key = key.lstrip("/").replace("..", "")
        target = self.base_path / bucket_kind / safe_key
        target.parent.mkdir(parents=True, exist_ok=True)
        return target

    def put_object(
        self, bucket_kind: str, key: str, data: bytes, content_type: str = "text/csv"
    ) -> StoredObject:
        target = self._resolve(bucket_kind, key)
        with _interprocess_file_lock(self._lock_dir, target):
            _atomic_write_bytes(target, data)
        return StoredObject(
            bucket=f"local-{bucket_kind}",
            key=key,
            content_type=content_type,
            size_bytes=len(data),
            provider=self.provider_name,
            location=f"local://{bucket_kind}/{key}",
        )

    def get_object(self, bucket_kind: str, key: str) -> bytes:
        target = self._resolve(bucket_kind, key)
        with _interprocess_file_lock(self._lock_dir, target):
            return target.read_bytes()

    def health_info(self) -> dict[str, Any]:
        return {"provider": self.provider_name, "base_dir": str(self.base_path)}


class LocalQueueAdapter:
    provider_name = CloudProviderKind.LOCAL.value

    def __init__(self, base_dir: str) -> None:
        self.queue_dir = Path(base_dir) / "_queues"
        self.queue_dir.mkdir(parents=True, exist_ok=True)
        self._lock_dir = self.queue_dir / "_locks"

    def _file(self, name: str) -> Path:
        return self.queue_dir / f"{name}.json"

    def _lock(self, name: str) -> contextlib.AbstractContextManager[None]:
        return _interprocess_file_lock(self._lock_dir, self._file(name))

    def _load(self, name: str) -> list[dict[str, Any]]:
        path = self._file(name)
        if not path.exists():
            return []
        loaded: list[dict[str, Any]] = json.loads(path.read_text(encoding="utf-8"))
        return loaded

    def _save(self, name: str, items: list[dict[str, Any]]) -> None:
        path = self._file(name)
        payload = json.dumps(items, indent=2).encode("utf-8")
        _atomic_write_bytes(path, payload)

    def enqueue(self, lane: str, payload: dict[str, Any]) -> str:
        with self._lock(lane):
            items = self._load(lane)
            msg_id = str(uuid4())
            items.append(
                {
                    "message_id": msg_id,
                    "receipt_handle": msg_id,
                    "payload": payload,
                    "enqueued_at": datetime.now(UTC).isoformat(),
                }
            )
            self._save(lane, items)
            return msg_id

    def receive(self, lane: str, max_messages: int = 5) -> list[QueueMessage]:
        with self._lock(lane):
            items = self._load(lane)[:max_messages]
            return [
                QueueMessage(
                    message_id=str(item["message_id"]),
                    queue_name=f"local-{lane}",
                    payload=dict(item["payload"]),
                    receipt_handle=str(item["receipt_handle"]),
                )
                for item in items
            ]

    def ack(self, lane: str, receipt_handle: str) -> None:
        with self._lock(lane):
            items = [i for i in self._load(lane) if i["receipt_handle"] != receipt_handle]
            self._save(lane, items)

    def send_to_dlq(self, lane: str, payload: dict[str, Any], reason: str) -> str:
        dlq_name = f"{lane}-dlq"
        with self._lock(dlq_name):
            items = self._load(dlq_name)
            msg_id = str(uuid4())
            items.append(
                {
                    "message_id": msg_id,
                    "reason": reason,
                    "payload": payload,
                    "dead_lettered_at": datetime.now(UTC).isoformat(),
                }
            )
            self._save(dlq_name, items)
            return msg_id

    def list_dlq(self, lane: str) -> list[dict[str, Any]]:
        dlq_name = f"{lane}-dlq"
        with self._lock(dlq_name):
            return self._load(dlq_name)


class LocalSecretProviderAdapter:
    provider_name = CloudProviderKind.LOCAL.value

    def describe_secret(self, logical_name: str) -> dict[str, Any]:
        return {
            "provider": self.provider_name,
            "name": logical_name,
            "status": "out-of-band-configured",
            "plaintext_in_state": False,
        }
