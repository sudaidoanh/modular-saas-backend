from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import redis

from app.shared_kernel.domain.ports import QueueMessage

_ENQUEUE_LUA = """
redis.call('HSET', KEYS[2], ARGV[1], ARGV[2])
redis.call('RPUSH', KEYS[1], ARGV[1])
return 1
"""

_RECEIVE_LUA = """
local limit = tonumber(ARGV[1])
if not limit or limit <= 0 then
    return {}
end
local ids = redis.call('LRANGE', KEYS[1], 0, limit - 1)
if #ids == 0 then
    return {}
end
local out = {}
local chunk_size = 500
for start_idx = 1, #ids, chunk_size do
    local end_idx = math.min(start_idx + chunk_size - 1, #ids)
    local payloads = redis.call('HMGET', KEYS[2], unpack(ids, start_idx, end_idx))
    for i = 1, #payloads do
        if payloads[i] then
            table.insert(out, payloads[i])
        end
    end
end
return out
"""

_ACK_LUA = """
local removed = redis.call('LREM', KEYS[1], 1, ARGV[1])
redis.call('HDEL', KEYS[2], ARGV[1])
return removed
"""


class RedisQueueAdapter:
    """Multi-worker / multi-node Redis-backed QueuePort using Cluster-safe atomic Lua scripts."""

    provider_name = "redis"

    def __init__(self, client: redis.Redis, *, key_prefix: str = "msb") -> None:
        self._client = client
        self._prefix = key_prefix.strip(":") or "msb"
        self._enqueue_script = client.register_script(_ENQUEUE_LUA)
        self._receive_script = client.register_script(_RECEIVE_LUA)
        self._ack_script = client.register_script(_ACK_LUA)

    def _ids_key(self, lane: str) -> str:
        # Hash-tag by lane so KEYS[1] and KEYS[2] map to the same Redis Cluster slot
        return f"{self._prefix}:queue:{{{lane}}}:ids"

    def _payloads_key(self, lane: str) -> str:
        return f"{self._prefix}:queue:{{{lane}}}:payloads"

    def _dlq_key(self, lane: str) -> str:
        return f"{self._prefix}:queue:{{{lane}}}:dlq"

    def enqueue(self, lane: str, payload: dict[str, Any]) -> str:
        msg_id = str(uuid4())
        envelope = json.dumps(
            {
                "message_id": msg_id,
                "receipt_handle": msg_id,
                "payload": payload,
                "enqueued_at": datetime.now(UTC).isoformat(),
            }
        )
        self._enqueue_script(
            keys=[self._ids_key(lane), self._payloads_key(lane)],
            args=[msg_id, envelope],
        )
        return msg_id

    def receive(self, lane: str, max_messages: int = 5) -> list[QueueMessage]:
        raw_items = self._receive_script(
            keys=[self._ids_key(lane), self._payloads_key(lane)],
            args=[max(0, int(max_messages))],
        )
        messages: list[QueueMessage] = []
        for raw in raw_items or []:
            text_val = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
            item = json.loads(text_val)
            messages.append(
                QueueMessage(
                    message_id=str(item["message_id"]),
                    queue_name=f"redis-{lane}",
                    payload=dict(item["payload"]),
                    receipt_handle=str(item["receipt_handle"]),
                )
            )
        return messages

    def ack(self, lane: str, receipt_handle: str) -> None:
        self._ack_script(
            keys=[self._ids_key(lane), self._payloads_key(lane)],
            args=[receipt_handle],
        )

    def send_to_dlq(self, lane: str, payload: dict[str, Any], reason: str) -> str:
        msg_id = str(uuid4())
        envelope = json.dumps(
            {
                "message_id": msg_id,
                "reason": reason,
                "payload": payload,
                "dead_lettered_at": datetime.now(UTC).isoformat(),
            }
        )
        self._client.rpush(self._dlq_key(lane), envelope)
        return msg_id

    def list_dlq(self, lane: str) -> list[dict[str, Any]]:
        raw_items = self._client.lrange(self._dlq_key(lane), 0, -1)
        results: list[dict[str, Any]] = []
        for raw in raw_items or []:
            text_val = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
            results.append(json.loads(text_val))
        return results
