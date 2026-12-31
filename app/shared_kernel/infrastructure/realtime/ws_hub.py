from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import logging
import re
import threading
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol
from uuid import uuid4

from app.shared_kernel.infrastructure.cache.redis_client import get_redis_client
from app.shared_kernel.infrastructure.config import get_settings
from app.shared_kernel.infrastructure.observability.request_context import get_request_id

logger = logging.getLogger(__name__)

MAX_CHANNEL_NOTIFICATIONS = 50
VALID_SEVERITIES = frozenset({"info", "success", "warning", "error"})
_INTERNAL_NOTIFICATION_KEYS = frozenset({"_target_user_ids", "_exclude_roles"})
_SAFE_PREFIX_RE = re.compile(r"[^a-zA-Z0-9._:@-]+")


class WebSocketSender(Protocol):
    async def send_json(self, data: dict[str, Any]) -> None: ...


@dataclass(frozen=True)
class _ConnectionMeta:
    user_id: str | None = None
    role: str | None = None
    expires_at: datetime | None = None


def _normalize_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def _is_visible_to(
    item: dict[str, Any],
    *,
    user_id: str | None = None,
    role: str | None = None,
) -> bool:
    target_user_ids: frozenset[str] | None = item.get("_target_user_ids")
    if target_user_ids is not None and (user_id is None or user_id not in target_user_ids):
        return False
    exclude_roles: frozenset[str] | None = item.get("_exclude_roles")
    return not (exclude_roles is not None and role is not None and role in exclude_roles)


def _strip_internal_keys(item: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in item.items() if k not in _INTERNAL_NOTIFICATION_KEYS}


async def _safe_close_ws(ws: WebSocketSender, *, code: int, reason: str) -> None:
    close_fn = getattr(ws, "close", None)
    if not callable(close_fn):
        return
    try:
        res = close_fn(code=code, reason=reason)
        if inspect.isawaitable(res):
            await res
    except Exception:
        pass


class RealtimeNotificationHub:
    """Thread-safe, realm-isolated notification hub with multi-node Redis Pub/Sub fan-out."""

    def __init__(self, max_per_channel: int = MAX_CHANNEL_NOTIFICATIONS) -> None:
        self._max_per_channel = max(1, int(max_per_channel))
        self._node_id = uuid4().hex[:12]
        self._lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._buffers: dict[str, deque[dict[str, Any]]] = {}
        self._connections: dict[str, dict[WebSocketSender, _ConnectionMeta]] = {}
        self._pubsub_stop = threading.Event()
        self._pubsub_thread: threading.Thread | None = None
        self._pubsub_obj: Any = None
        self._pubsub_active = False
        self._pubsub_published = 0
        self._pubsub_received_remote = 0

    @staticmethod
    def _pubsub_channel() -> str:
        raw_prefix = get_settings().redis_key_prefix or "msb"
        safe_prefix = _SAFE_PREFIX_RE.sub("_", raw_prefix.strip()) or "msb"
        return f"{safe_prefix}:ws:broadcast"

    def bind_loop(self, loop: asyncio.AbstractEventLoop | None) -> None:
        with self._lock:
            self._loop = loop

    def start_pubsub(self) -> bool:
        """Start daemon Redis Pub/Sub listener for cross-node WS fan-out; degrades gracefully."""
        client = get_redis_client()
        if client is None:
            return False

        with self._lock:
            if self._pubsub_thread is not None and self._pubsub_thread.is_alive():
                return self._pubsub_active

        channel_name = self._pubsub_channel()
        pubsub: Any = None
        try:
            pubsub = client.pubsub(ignore_subscribe_messages=True)
            pubsub.subscribe(channel_name)
        except Exception:
            logger.warning(
                "Failed to subscribe WS hub to Redis Pub/Sub channel=%s; continuing local-only",
                channel_name,
                exc_info=True,
            )
            if pubsub is not None:
                with contextlib.suppress(Exception):
                    pubsub.close()
            return False

        with self._lock:
            self._pubsub_stop.clear()
            self._pubsub_obj = pubsub
            self._pubsub_active = True
            thread = threading.Thread(
                target=self._pubsub_listener_loop,
                args=(channel_name,),
                name=f"ws-hub-pubsub-{self._node_id}",
                daemon=True,
            )
            self._pubsub_thread = thread
            thread.start()
        return True

    def stop_pubsub(self) -> None:
        """Stop daemon Redis Pub/Sub listener and close subscriber socket cleanly."""
        self._pubsub_stop.set()
        with self._lock:
            pubsub = self._pubsub_obj
            thread = self._pubsub_thread
            self._pubsub_obj = None
            self._pubsub_thread = None
            self._pubsub_active = False

        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)

        if pubsub is not None:
            with contextlib.suppress(Exception):
                pubsub.unsubscribe()
            with contextlib.suppress(Exception):
                pubsub.close()

    def get_pubsub_status(self) -> dict[str, Any]:
        enabled = get_redis_client() is not None
        with self._lock:
            active = bool(
                self._pubsub_active
                and self._pubsub_thread is not None
                and self._pubsub_thread.is_alive()
            )
            published = self._pubsub_published
            received_remote = self._pubsub_received_remote
        return {
            "enabled": enabled,
            "active": active,
            "node_id": self._node_id,
            "published": published,
            "received_remote": received_remote,
        }

    def _publish_envelope_to_redis(self, envelope: dict[str, Any]) -> None:
        client = get_redis_client()
        if client is None:
            return
        try:
            payload = json.dumps(envelope, separators=(",", ":"), default=str)
            client.publish(self._pubsub_channel(), payload)
            with self._lock:
                self._pubsub_published += 1
        except Exception:
            logger.debug("Redis Pub/Sub publish failed; continuing local delivery", exc_info=True)

    def _pubsub_listener_loop(self, channel_name: str) -> None:
        while not self._pubsub_stop.is_set():
            with self._lock:
                pubsub = self._pubsub_obj
            if pubsub is None:
                break
            try:
                message = pubsub.get_message(timeout=0.2)
            except Exception:
                if self._pubsub_stop.is_set():
                    break
                with self._lock:
                    self._pubsub_active = False
                logger.debug("Redis Pub/Sub listener error; attempting reconnect", exc_info=True)
                if self._pubsub_stop.wait(0.5):
                    break
                self._reconnect_pubsub(channel_name)
                continue

            if not message or message.get("type") != "message":
                continue
            try:
                self._handle_remote_payload(message.get("data"))
            except Exception:
                logger.warning(
                    "Ignoring malformed Redis Pub/Sub payload on channel=%s",
                    channel_name,
                    exc_info=True,
                )

    def _reconnect_pubsub(self, channel_name: str) -> None:
        client = get_redis_client()
        if client is None or self._pubsub_stop.is_set():
            return
        new_pubsub: Any = None
        try:
            new_pubsub = client.pubsub(ignore_subscribe_messages=True)
            new_pubsub.subscribe(channel_name)
        except Exception:
            if new_pubsub is not None:
                with contextlib.suppress(Exception):
                    new_pubsub.close()
            return
        with self._lock:
            old_pubsub = self._pubsub_obj
            if self._pubsub_stop.is_set():
                with contextlib.suppress(Exception):
                    new_pubsub.close()
                return
            self._pubsub_obj = new_pubsub
            self._pubsub_active = True
        if old_pubsub is not None:
            with contextlib.suppress(Exception):
                old_pubsub.close()

    def _handle_remote_payload(self, raw_data: Any) -> None:
        try:
            raw_text = raw_data.decode("utf-8") if isinstance(raw_data, bytes) else str(raw_data)
            envelope = json.loads(raw_text)
        except Exception:
            return
        if not isinstance(envelope, dict):
            return
        if envelope.get("origin_node") == self._node_id:
            return

        with self._lock:
            self._pubsub_received_remote += 1

        event_kind = str(envelope.get("type", "notification"))
        if event_kind == "evict_user":
            target_uid = str(envelope.get("user_id", "")).strip()
            if not target_uid:
                return
            raw_code = envelope.get("code", 4401)
            try:
                code = (
                    int(raw_code)
                    if raw_code is not None and not isinstance(raw_code, bool)
                    else 4401
                )
            except (TypeError, ValueError):
                code = 4401
            reason = str(envelope.get("reason") or "Session expired or revoked")
            self._evict_local(target_uid, code=code, reason=reason)
            return

        channel = str(envelope.get("channel", "")).strip()
        notif = envelope.get("notification")
        if not channel or not isinstance(notif, dict):
            return

        stored_notification: dict[str, Any] = dict(notif)
        raw_targets = envelope.get("target_user_ids")
        if isinstance(raw_targets, list):
            stored_notification["_target_user_ids"] = frozenset(str(u) for u in raw_targets)
        raw_excludes = envelope.get("exclude_roles")
        if isinstance(raw_excludes, list):
            stored_notification["_exclude_roles"] = frozenset(str(r) for r in raw_excludes)

        with self._lock:
            buf = self._buffers.get(channel)
            if buf is None:
                buf = deque(maxlen=self._max_per_channel)
                self._buffers[channel] = buf
            buf.append(stored_notification)
            loop = self._loop
            has_subscribers = bool(self._connections.get(channel))

        if has_subscribers and loop is not None and not loop.is_closed():
            with contextlib.suppress(RuntimeError):
                asyncio.run_coroutine_threadsafe(
                    self._broadcast(channel, dict(stored_notification)),
                    loop,
                )

    async def register(
        self,
        channel: str,
        ws: WebSocketSender,
        *,
        user_id: str | None = None,
        role: str | None = None,
        expires_at: datetime | None = None,
    ) -> None:
        meta = _ConnectionMeta(
            user_id=str(user_id) if user_id is not None else None,
            role=str(role) if role is not None else None,
            expires_at=_normalize_utc(expires_at),
        )
        with self._lock:
            if self._loop is None:
                with contextlib.suppress(RuntimeError):
                    self._loop = asyncio.get_running_loop()
            self._connections.setdefault(channel, {})[ws] = meta

    async def unregister(self, channel: str, ws: WebSocketSender) -> None:
        with self._lock:
            conns = self._connections.get(channel)
            if conns is not None:
                conns.pop(ws, None)
                if not conns:
                    self._connections.pop(channel, None)

    def get_connection_expiry(self, channel: str, ws: WebSocketSender) -> datetime | None:
        with self._lock:
            conns = self._connections.get(channel)
            if conns is None:
                return None
            meta = conns.get(ws)
            return meta.expires_at if meta is not None else None

    def update_user_expiry(self, user_id: str, expires_at: datetime | None) -> int:
        target_uid = str(user_id)
        norm_exp = _normalize_utc(expires_at)
        updated = 0
        with self._lock:
            for conns in self._connections.values():
                for ws, meta in list(conns.items()):
                    if meta.user_id == target_uid:
                        conns[ws] = _ConnectionMeta(
                            user_id=meta.user_id,
                            role=meta.role,
                            expires_at=norm_exp,
                        )
                        updated += 1
        return updated

    async def _close_sockets(self, sockets: list[WebSocketSender], code: int, reason: str) -> None:
        for ws in sockets:
            await _safe_close_ws(ws, code=code, reason=reason)

    def _evict_local(
        self,
        target_uid: str,
        *,
        code: int = 4401,
        reason: str = "Session expired or revoked",
    ) -> int:
        evicted: list[WebSocketSender] = []
        with self._lock:
            for channel in list(self._connections.keys()):
                conns = self._connections[channel]
                for ws, meta in list(conns.items()):
                    if meta.user_id == target_uid:
                        evicted.append(ws)
                        conns.pop(ws, None)
                if not conns:
                    self._connections.pop(channel, None)
            loop = self._loop

        if evicted and loop is not None and not loop.is_closed():
            try:
                try:
                    running_loop = asyncio.get_running_loop()
                except RuntimeError:
                    running_loop = None

                if running_loop is loop:
                    loop.create_task(self._close_sockets(evicted, code, reason))
                else:
                    fut = asyncio.run_coroutine_threadsafe(
                        self._close_sockets(evicted, code, reason), loop
                    )
                    with contextlib.suppress(Exception):
                        fut.result(timeout=1.0)
            except RuntimeError:
                logger.debug(
                    "Skipping WS eviction close for user_id=%s; event loop closed", target_uid
                )

        return len(evicted)

    def evict_user(
        self,
        user_id: str,
        code: int = 4401,
        reason: str = "Session expired or revoked",
    ) -> int:
        target_uid = str(user_id)
        evicted_count = self._evict_local(target_uid, code=code, reason=reason)
        self._publish_envelope_to_redis(
            {
                "type": "evict_user",
                "origin_node": self._node_id,
                "user_id": target_uid,
                "code": int(code),
                "reason": reason,
            }
        )
        return evicted_count

    async def _broadcast(self, channel: str, stored_notification: dict[str, Any]) -> None:
        now = datetime.now(UTC)
        expired_targets: list[WebSocketSender] = []
        deliveries: list[tuple[WebSocketSender, dict[str, Any]]] = []
        public_notification = _strip_internal_keys(stored_notification)

        with self._lock:
            conns = self._connections.get(channel)
            if not conns:
                return
            buf = self._buffers.get(channel)
            for ws, meta in list(conns.items()):
                if meta.expires_at is not None and meta.expires_at <= now:
                    expired_targets.append(ws)
                    conns.pop(ws, None)
                    continue
                if not _is_visible_to(
                    stored_notification,
                    user_id=meta.user_id,
                    role=meta.role,
                ):
                    continue
                unread = (
                    sum(
                        1
                        for item in buf
                        if not item["read"]
                        and _is_visible_to(item, user_id=meta.user_id, role=meta.role)
                    )
                    if buf
                    else 0
                )
                deliveries.append(
                    (
                        ws,
                        {
                            "type": "notification",
                            "channel": channel,
                            "unread_count": unread,
                            "notification": dict(public_notification),
                        },
                    )
                )
            if not conns:
                self._connections.pop(channel, None)

        for ws in expired_targets:
            await _safe_close_ws(ws, code=4401, reason="Session expired or revoked")

        if not deliveries:
            return

        dead: list[WebSocketSender] = []
        for ws, payload in deliveries:
            try:
                await ws.send_json(payload)
            except Exception:
                dead.append(ws)

        if dead:
            with self._lock:
                conns = self._connections.get(channel)
                if conns is not None:
                    for ws in dead:
                        conns.pop(ws, None)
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
        target_user_ids: Iterable[str] | None = None,
        exclude_roles: Iterable[str] | None = None,
    ) -> dict[str, Any]:
        norm_severity = severity if severity in VALID_SEVERITIES else "info"
        req_id = get_request_id()
        meta = dict(metadata) if metadata else {}
        if req_id is not None:
            meta.setdefault("request_id", req_id)
        notification: dict[str, Any] = {
            "id": str(uuid4()),
            "channel": channel,
            "event_type": event_type,
            "severity": norm_severity,
            "title": title,
            "message": message,
            "metadata": meta,
            "request_id": req_id,
            "read": False,
            "created_at": datetime.now(UTC).isoformat(),
        }
        target_set: frozenset[str] | None = None
        exclude_set: frozenset[str] | None = None
        if target_user_ids is not None:
            target_set = frozenset(str(u) for u in target_user_ids)
            notification["_target_user_ids"] = target_set
        if exclude_roles is not None:
            exclude_set = frozenset(str(r) for r in exclude_roles)
            notification["_exclude_roles"] = exclude_set

        with self._lock:
            buf = self._buffers.get(channel)
            if buf is None:
                buf = deque(maxlen=self._max_per_channel)
                self._buffers[channel] = buf
            buf.append(notification)
            loop = self._loop
            has_subscribers = bool(self._connections.get(channel))

        if has_subscribers and loop is not None and not loop.is_closed():
            stored_copy = dict(notification)
            try:
                try:
                    running_loop = asyncio.get_running_loop()
                except RuntimeError:
                    running_loop = None

                if running_loop is loop:
                    loop.create_task(self._broadcast(channel, stored_copy))
                else:
                    asyncio.run_coroutine_threadsafe(self._broadcast(channel, stored_copy), loop)
            except RuntimeError:
                logger.debug("Skipping WS broadcast for channel=%s; event loop closed", channel)

        public_notification = _strip_internal_keys(notification)
        self._publish_envelope_to_redis(
            {
                "type": "notification",
                "origin_node": self._node_id,
                "channel": channel,
                "notification": public_notification,
                "target_user_ids": sorted(target_set) if target_set is not None else None,
                "exclude_roles": sorted(exclude_set) if exclude_set is not None else None,
            }
        )
        return public_notification

    def publish_platform(
        self,
        event_type: str,
        title: str,
        message: str,
        *,
        severity: str = "info",
        metadata: dict[str, Any] | None = None,
        target_user_ids: Iterable[str] | None = None,
        exclude_roles: Iterable[str] | None = None,
    ) -> dict[str, Any]:
        return self.publish(
            "platform",
            event_type,
            title,
            message,
            severity=severity,
            metadata=metadata,
            target_user_ids=target_user_ids,
            exclude_roles=exclude_roles,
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
        target_user_ids: Iterable[str] | None = None,
        exclude_roles: Iterable[str] | None = None,
    ) -> dict[str, Any]:
        slug = company_slug.strip().lower()
        return self.publish(
            f"tenant:{slug}",
            event_type,
            title,
            message,
            severity=severity,
            metadata=metadata,
            target_user_ids=target_user_ids,
            exclude_roles=exclude_roles,
        )

    def list_notifications(
        self,
        channel: str,
        limit: int = 30,
        *,
        user_id: str | None = None,
        role: str | None = None,
    ) -> list[dict[str, Any]]:
        safe_limit = max(1, min(int(limit), self._max_per_channel))
        with self._lock:
            buf = self._buffers.get(channel)
            if not buf:
                return []
            visible = [
                _strip_internal_keys(item)
                for item in reversed(buf)
                if _is_visible_to(item, user_id=user_id, role=role)
            ]
            return visible[:safe_limit]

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

    def unread_count(
        self,
        channel: str,
        *,
        user_id: str | None = None,
        role: str | None = None,
    ) -> int:
        with self._lock:
            buf = self._buffers.get(channel)
            if not buf:
                return 0
            return sum(
                1
                for item in buf
                if not item["read"] and _is_visible_to(item, user_id=user_id, role=role)
            )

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
