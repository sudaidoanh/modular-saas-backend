from __future__ import annotations

import asyncio
import logging
import threading
from collections import deque
from datetime import UTC, datetime
from typing import Any, Protocol
from uuid import uuid4

logger = logging.getLogger(__name__)

MAX_CHANNEL_NOTIFICATIONS = 50
VALID_SEVERITIES = frozenset({"info", "success", "warning", "error"})


class WebSocketSender(Protocol):
    async def send_json(self, data: dict[str, Any]) -> None: ...


class RealtimeNotificationHub:
    """Thread-safe, realm-isolated notification hub bridging sync code to async WebSockets."""

    def __init__(self, max_per_channel: int = MAX_CHANNEL_NOTIFICATIONS) -> None:
        self._max_per_channel = max(1, int(max_per_channel))
        self._lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._buffers: dict[str, deque[dict[str, Any]]] = {}
        self._connections: dict[str, set[WebSocketSender]] = {}

    def bind_loop(self, loop: asyncio.AbstractEventLoop | None) -> None:
        with self._lock:
            self._loop = loop

    async def register(self, channel: str, ws: WebSocketSender) -> None:
        with self._lock:
            self._connections.setdefault(channel, set()).add(ws)

    async def unregister(self, channel: str, ws: WebSocketSender) -> None:
        with self._lock:
            conns = self._connections.get(channel)
            if conns is not None:
                conns.discard(ws)
                if not conns:
                    self._connections.pop(channel, None)

    async def _broadcast(self, channel: str, payload: dict[str, Any]) -> None:
        with self._lock:
            targets = list(self._connections.get(channel, ()))

        if not targets:
            return

        dead: list[WebSocketSender] = []
        for ws in targets:
            try:
                await ws.send_json(payload)
            except Exception:
                dead.append(ws)

        if dead:
            with self._lock:
                conns = self._connections.get(channel)
                if conns is not None:
                    for ws in dead:
                        conns.discard(ws)
                    if not conns:
                        self._connections.pop(channel, None)

    def publish(
        self,
        channel: str,
        event_type: str,
        title: str,
        message: str,
        *,
        severity: str = "info",
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        norm_severity = severity if severity in VALID_SEVERITIES else "info"
        notification: dict[str, Any] = {
            "id": str(uuid4()),
            "channel": channel,
            "event_type": event_type,
            "severity": norm_severity,
            "title": title,
            "message": message,
            "metadata": dict(metadata) if metadata else {},
            "read": False,
            "created_at": datetime.now(UTC).isoformat(),
        }

        with self._lock:
            buf = self._buffers.get(channel)
            if buf is None:
                buf = deque(maxlen=self._max_per_channel)
                self._buffers[channel] = buf
            buf.append(notification)
            unread = sum(1 for item in buf if not item["read"])
            loop = self._loop
            has_subscribers = bool(self._connections.get(channel))

        if has_subscribers and loop is not None and not loop.is_closed():
            ws_payload: dict[str, Any] = {
                "type": "notification",
                "channel": channel,
                "unread_count": unread,
                "notification": dict(notification),
            }
            try:
                try:
                    running_loop = asyncio.get_running_loop()
                except RuntimeError:
                    running_loop = None

                if running_loop is loop:
                    loop.create_task(self._broadcast(channel, ws_payload))
                else:
                    asyncio.run_coroutine_threadsafe(self._broadcast(channel, ws_payload), loop)
            except RuntimeError:
                logger.debug("Skipping WS broadcast for channel=%s; event loop closed", channel)

        return dict(notification)

    def publish_platform(
        self,
        event_type: str,
        title: str,
        message: str,
        *,
        severity: str = "info",
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return self.publish(
            "platform",
            event_type,
            title,
            message,
            severity=severity,
            metadata=metadata,
        )

    def publish_tenant(
        self,
        company_slug: str,
        event_type: str,
        title: str,
        message: str,
        *,
        severity: str = "info",
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        slug = company_slug.strip().lower()
        return self.publish(
            f"tenant:{slug}",
            event_type,
            title,
            message,
            severity=severity,
            metadata=metadata,
        )

    def list_notifications(self, channel: str, limit: int = 30) -> list[dict[str, Any]]:
        safe_limit = max(1, min(int(limit), self._max_per_channel))
        with self._lock:
            buf = self._buffers.get(channel)
            if not buf:
                return []
            items = list(reversed(buf))[:safe_limit]
            return [dict(item) for item in items]

    def mark_all_read(self, channel: str) -> int:
        with self._lock:
            buf = self._buffers.get(channel)
            if not buf:
                return 0
            marked = 0
            for item in buf:
                if not item["read"]:
                    item["read"] = True
                    marked += 1
            return marked

    def unread_count(self, channel: str) -> int:
        with self._lock:
            buf = self._buffers.get(channel)
            if not buf:
                return 0
            return sum(1 for item in buf if not item["read"])

    def connection_stats(self) -> dict[str, int]:
        with self._lock:
            platform_connections = len(self._connections.get("platform", ()))
            tenant_connections = sum(
                len(conns) for ch, conns in self._connections.items() if ch.startswith("tenant:")
            )
            return {
                "platform_connections": platform_connections,
                "tenant_connections": tenant_connections,
            }

    def reset(self, *, clear_loop: bool = False) -> None:
        with self._lock:
            self._buffers.clear()
            self._connections.clear()
            if clear_loop:
                self._loop = None


notification_hub = RealtimeNotificationHub()
