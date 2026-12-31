from __future__ import annotations

import contextlib
import json
import os
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from app.shared_kernel.domain.constants import CloudProviderKind
from app.shared_kernel.domain.ports import QueueMessage, StoredObject

_PATH_LOCKS_GUARD = threading.Lock()
_PATH_LOCKS: dict[str, threading.RLock] = {}


def _lock_for_path(path: Path) -> threading.RLock:
    key = str(path.resolve())
    with _PATH_LOCKS_GUARD:
        lock = _PATH_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _PATH_LOCKS[key] = lock
        return lock


def _atomic_write_bytes(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.with_name(f".{target.name}.{uuid4().hex}.tmp")
    try:
        with open(tmp_path, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, target)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp_path.unlink(missing_ok=True)
        raise


class LocalObjectStorageAdapter:
    provider_name = CloudProviderKind.LOCAL.value

    def __init__(self, base_dir: str) -> None:
        self.base_path = Path(base_dir)
        self.base_path.mkdir(parents=True, exist_ok=True)

    def _resolve(self, bucket_kind: str, key: str) -> Path:
        safe_key = key.lstrip("/").replace("..", "")
        target = self.base_path / bucket_kind / safe_key
        target.parent.mkdir(parents=True, exist_ok=True)
        return target

    def put_object(
        self, bucket_kind: str, key: str, data: bytes, content_type: str = "text/csv"
    ) -> StoredObject:
        target = self._resolve(bucket_kind, key)
        with _lock_for_path(target):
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
        with _lock_for_path(target):
            return target.read_bytes()

    def health_info(self) -> dict[str, Any]:
        return {"provider": self.provider_name, "base_dir": str(self.base_path)}


class LocalQueueAdapter:
    provider_name = CloudProviderKind.LOCAL.value

    def __init__(self, base_dir: str) -> None:
        self.queue_dir = Path(base_dir) / "_queues"
        self.queue_dir.mkdir(parents=True, exist_ok=True)

    def _file(self, name: str) -> Path:
        return self.queue_dir / f"{name}.json"

    def _lock(self, name: str) -> threading.RLock:
        return _lock_for_path(self._file(name))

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
