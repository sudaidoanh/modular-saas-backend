from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from app.shared_kernel.domain.constants import CloudProviderKind
from app.shared_kernel.domain.ports import QueueMessage, StoredObject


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
        target.write_bytes(data)
        return StoredObject(
            bucket=f"local-{bucket_kind}",
            key=key,
            content_type=content_type,
            size_bytes=len(data),
            provider=self.provider_name,
            location=f"local://{bucket_kind}/{key}",
        )

    def get_object(self, bucket_kind: str, key: str) -> bytes:
        return self._resolve(bucket_kind, key).read_bytes()

    def health_info(self) -> dict[str, Any]:
        return {"provider": self.provider_name, "base_dir": str(self.base_path)}


class LocalQueueAdapter:
    provider_name = CloudProviderKind.LOCAL.value

    def __init__(self, base_dir: str) -> None:
        self.queue_dir = Path(base_dir) / "_queues"
        self.queue_dir.mkdir(parents=True, exist_ok=True)

    def _file(self, name: str) -> Path:
        return self.queue_dir / f"{name}.json"

    def _load(self, name: str) -> list[dict[str, Any]]:
        path = self._file(name)
        if not path.exists():
            return []
        loaded: list[dict[str, Any]] = json.loads(path.read_text(encoding="utf-8"))
        return loaded

    def _save(self, name: str, items: list[dict[str, Any]]) -> None:
        self._file(name).write_text(json.dumps(items, indent=2), encoding="utf-8")

    def enqueue(self, lane: str, payload: dict[str, Any]) -> str:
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
        items = [i for i in self._load(lane) if i["receipt_handle"] != receipt_handle]
        self._save(lane, items)

    def send_to_dlq(self, lane: str, payload: dict[str, Any], reason: str) -> str:
        dlq_name = f"{lane}-dlq"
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
        return self._load(f"{lane}-dlq")


class LocalSecretProviderAdapter:
    provider_name = CloudProviderKind.LOCAL.value

    def describe_secret(self, logical_name: str) -> dict[str, Any]:
        return {
            "provider": self.provider_name,
            "name": logical_name,
            "status": "out-of-band-configured",
            "plaintext_in_state": False,
        }
