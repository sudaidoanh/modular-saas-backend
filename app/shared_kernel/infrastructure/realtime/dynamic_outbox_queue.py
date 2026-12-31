from __future__ import annotations

import logging
import queue
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from app.shared_kernel.domain.exceptions import NotFoundError
from app.shared_kernel.domain.gateway_registry import (
    get_company_context_resolver,
    get_outbox_runtime_port,
)
from app.shared_kernel.infrastructure.config import get_settings
from app.shared_kernel.infrastructure.observability.request_context import (
    bind_request_context,
    get_request_id,
)
from app.shared_kernel.infrastructure.realtime.ws_hub import notification_hub

logger = logging.getLogger(__name__)

OutboxProcessor = Callable[[str, str | None], dict[str, int]]
_OutboxJob = tuple[str, str | None, float, str | None]


def _default_outbox_processor(company_slug: str, event_id: str | None) -> dict[str, int]:
    ctx = get_company_context_resolver().get_company_by_slug(company_slug)
    if ctx is None:
        raise NotFoundError(f"Company '{company_slug}' not found")
    return get_outbox_runtime_port().relay_pending_events(
        ctx,
        max_batch=10,
        retry_backoff_seconds=30,
        target_event_id=event_id,
    )


@dataclass
class _QueuePartition:
    queue_id: str
    q: queue.Queue[_OutboxJob | None]
    worker: threading.Thread
    stop_event: threading.Event
    last_active_monotonic: float = field(default_factory=time.monotonic)
    processed_count: int = 0
    busy: bool = False


class DynamicOutboxQueueManager:
    """Thread-safe partitioned outbox queue pool with dynamic auto-scaling under load."""

    def __init__(
        self,
        *,
        min_queues: int | None = None,
        max_queues: int | None = None,
        scale_up_depth_threshold: int | None = None,
        scale_up_latency_ms: float | None = None,
        scale_down_idle_seconds: float | None = None,
        auto_dispatch_enabled: bool | None = None,
        processor: OutboxProcessor | None = None,
    ) -> None:
        settings = get_settings()
        self._lock = threading.Lock()
        self._idle_cond = threading.Condition(self._lock)

        self._min_queues = max(
            1, int(min_queues if min_queues is not None else settings.outbox_min_queues)
        )
        raw_max = int(max_queues if max_queues is not None else settings.outbox_max_queues)
        self._max_queues = max(self._min_queues, raw_max)
        self._scale_up_depth_threshold = max(
            1,
            int(
                scale_up_depth_threshold
                if scale_up_depth_threshold is not None
                else settings.outbox_scale_up_depth_threshold
            ),
        )
        self._scale_up_latency_ms = max(
            1.0,
            float(
                scale_up_latency_ms
                if scale_up_latency_ms is not None
                else settings.outbox_scale_up_latency_ms
            ),
        )
        self._scale_down_idle_seconds = max(
            0.01,
            float(
                scale_down_idle_seconds
                if scale_down_idle_seconds is not None
                else settings.outbox_scale_down_idle_seconds
            ),
        )
        self._auto_dispatch_enabled = (
            bool(auto_dispatch_enabled)
            if auto_dispatch_enabled is not None
            else bool(settings.outbox_auto_dispatch)
        )
        self._processor: OutboxProcessor = processor or _default_outbox_processor

        self._running = False
        self._partitions: list[_QueuePartition] = []
        self._next_partition_seq = 1
        self._pending_jobs = 0

        self._total_dispatched = 0
        self._total_relayed = 0
        self._total_failed = 0
        self._total_dead_lettered = 0
        self._scale_up_count = 0
        self._scale_down_count = 0
        self._latency_samples_ms: deque[float] = deque(maxlen=50)
        self._recent_scale_events: deque[dict[str, Any]] = deque(maxlen=20)

    def configure(
        self,
        *,
        min_queues: int | None = None,
        max_queues: int | None = None,
        scale_up_depth_threshold: int | None = None,
        scale_up_latency_ms: float | None = None,
        scale_down_idle_seconds: float | None = None,
        auto_dispatch_enabled: bool | None = None,
        processor: OutboxProcessor | None = None,
        reset_stats: bool = False,
    ) -> None:
        was_running = False
        with self._lock:
            was_running = self._running
        if was_running:
            self.stop()

        with self._lock:
            if min_queues is not None:
                self._min_queues = max(1, int(min_queues))
            if max_queues is not None:
                self._max_queues = max(self._min_queues, int(max_queues))
            else:
                self._max_queues = max(self._min_queues, self._max_queues)
            if scale_up_depth_threshold is not None:
                self._scale_up_depth_threshold = max(1, int(scale_up_depth_threshold))
            if scale_up_latency_ms is not None:
                self._scale_up_latency_ms = max(1.0, float(scale_up_latency_ms))
            if scale_down_idle_seconds is not None:
                self._scale_down_idle_seconds = max(0.01, float(scale_down_idle_seconds))
            if auto_dispatch_enabled is not None:
                self._auto_dispatch_enabled = bool(auto_dispatch_enabled)
            if processor is not None:
                self._processor = processor
            if reset_stats:
                self._reset_stats_locked()

        if was_running:
            self.start()

    def reset_to_settings(self) -> None:
        settings = get_settings()
        self.stop()
        with self._lock:
            self._min_queues = max(1, int(settings.outbox_min_queues))
            self._max_queues = max(self._min_queues, int(settings.outbox_max_queues))
            self._scale_up_depth_threshold = max(1, int(settings.outbox_scale_up_depth_threshold))
            self._scale_up_latency_ms = max(1.0, float(settings.outbox_scale_up_latency_ms))
            self._scale_down_idle_seconds = max(
                0.01, float(settings.outbox_scale_down_idle_seconds)
            )
            self._auto_dispatch_enabled = bool(settings.outbox_auto_dispatch)
            self._processor = _default_outbox_processor
            self._reset_stats_locked()

    def _reset_stats_locked(self) -> None:
        self._next_partition_seq = 1
        self._pending_jobs = 0
        self._total_dispatched = 0
        self._total_relayed = 0
        self._total_failed = 0
        self._total_dead_lettered = 0
        self._scale_up_count = 0
        self._scale_down_count = 0
        self._latency_samples_ms.clear()
        self._recent_scale_events.clear()

    def _avg_latency_locked(self) -> float:
        if not self._latency_samples_ms:
            return 0.0
        return sum(self._latency_samples_ms) / len(self._latency_samples_ms)

    def _spawn_partition_locked(self) -> _QueuePartition:
        queue_id = f"queue-{self._next_partition_seq}"
        self._next_partition_seq += 1
        part_queue: queue.Queue[_OutboxJob | None] = queue.Queue()
        stop_event = threading.Event()
        placeholder_thread = threading.Thread(target=lambda: None, daemon=True)
        partition = _QueuePartition(
            queue_id=queue_id,
            q=part_queue,
            worker=placeholder_thread,
            stop_event=stop_event,
            last_active_monotonic=time.monotonic(),
        )
        worker = threading.Thread(
            target=self._worker_loop,
            args=(partition,),
            name=f"outbox-{queue_id}",
            daemon=True,
        )
        partition.worker = worker
        self._partitions.append(partition)
        worker.start()
        return partition

    def start(self) -> None:
        with self._lock:
            if self._running:
                return
            self._running = True
            while len(self._partitions) < self._min_queues:
                self._spawn_partition_locked()

    def stop(self, timeout: float = 5.0) -> None:
        with self._lock:
            self._running = False
            partitions = list(self._partitions)
            self._partitions.clear()
            for part in partitions:
                part.stop_event.set()
                part.q.put(None)
            self._idle_cond.notify_all()

        deadline = time.monotonic() + max(0.1, float(timeout))
        current = threading.current_thread()
        for part in partitions:
            if part.worker is current:
                continue
            remaining = max(0.05, deadline - time.monotonic())
            part.worker.join(timeout=remaining)

    def pause_auto_dispatch(self) -> None:
        with self._lock:
            self._auto_dispatch_enabled = False

    def resume_auto_dispatch(self) -> None:
        with self._lock:
            self._auto_dispatch_enabled = True

    def dispatch_if_enabled(
        self,
        company_slug: str,
        event_id: str | None = None,
        *,
        request_id: str | None = None,
    ) -> str | None:
        with self._lock:
            if not self._auto_dispatch_enabled:
                return None
        return self.enqueue(company_slug, event_id, request_id=request_id)

    def enqueue(
        self,
        company_slug: str,
        event_id: str | None = None,
        *,
        request_id: str | None = None,
    ) -> str:
        norm_slug = company_slug.strip().lower()
        captured_request_id = request_id if request_id is not None else get_request_id()
        scaled_up_info: dict[str, Any] | None = None

        with self._lock:
            if not self._running:
                self._running = True
                while len(self._partitions) < self._min_queues:
                    self._spawn_partition_locked()

            active_queues = len(self._partitions)
            total_depth = sum(p.q.qsize() for p in self._partitions)
            avg_latency_ms = self._avg_latency_locked()

            reason: str | None = None
            if active_queues < self._max_queues:
                if total_depth >= active_queues * self._scale_up_depth_threshold:
                    reason = "depth_threshold"
                elif total_depth > 0 and avg_latency_ms >= self._scale_up_latency_ms:
                    reason = "latency_threshold"

            if reason is not None:
                self._spawn_partition_locked()
                self._scale_up_count += 1
                new_active = len(self._partitions)
                scale_event = {
                    "action": "scale_up",
                    "active_queues": new_active,
                    "reason": reason,
                    "depth": total_depth,
                    "avg_latency_ms": round(avg_latency_ms, 2),
                    "timestamp": datetime.now(UTC).isoformat(),
                }
                self._recent_scale_events.append(scale_event)
                scaled_up_info = {
                    "active_queues": new_active,
                    "depth": total_depth,
                    "avg_latency_ms": round(avg_latency_ms, 2),
                    "reason": reason,
                }

            target = min(
                self._partitions,
                key=lambda p: (p.q.qsize() + (1 if p.busy else 0), p.queue_id),
            )
            self._total_dispatched += 1
            self._pending_jobs += 1
            target.q.put((norm_slug, event_id, time.monotonic(), captured_request_id))
            target_id = target.queue_id

        if scaled_up_info is not None:
            notification_hub.publish_platform(
                "outbox.queue_scaled_up",
                "Outbox Queue Scaled Up",
                (
                    f"Dynamic outbox pool scaled to {scaled_up_info['active_queues']} active "
                    f"queue partitions (depth={scaled_up_info['depth']})."
                ),
                severity="warning",
                metadata=scaled_up_info,
            )
            notification_hub.publish_tenant(
                norm_slug,
                "outbox.queue_scaled_up",
                "Outbox Queue Scaled Up",
                (
                    f"Outbox dispatcher auto-scaled to {scaled_up_info['active_queues']} "
                    "worker partitions to clear burst backlog."
                ),
                severity="warning",
                metadata={
                    "active_queues": scaled_up_info["active_queues"],
                    "depth": scaled_up_info["depth"],
                    "reason": scaled_up_info["reason"],
                },
            )

        return target_id

    def rebalance_idle(self, now_monotonic: float | None = None) -> int:
        now = time.monotonic() if now_monotonic is None else float(now_monotonic)
        stopped: list[_QueuePartition] = []

        with self._lock:
            if len(self._partitions) <= self._min_queues:
                return 0

            excess_allowed = len(self._partitions) - self._min_queues
            # Prefer retiring the newest partitions while preserving primary partitions
            candidates = list(reversed(self._partitions))
            for part in candidates:
                if len(stopped) >= excess_allowed:
                    break
                if (
                    part.q.unfinished_tasks == 0
                    and (now - part.last_active_monotonic) >= self._scale_down_idle_seconds
                ):
                    part.stop_event.set()
                    part.q.put(None)
                    self._partitions.remove(part)
                    stopped.append(part)
                    self._scale_down_count += 1
                    total_depth = sum(p.q.qsize() for p in self._partitions)
                    avg_latency_ms = self._avg_latency_locked()
                    self._recent_scale_events.append(
                        {
                            "action": "scale_down",
                            "active_queues": len(self._partitions),
                            "reason": "idle_timeout",
                            "depth": total_depth,
                            "avg_latency_ms": round(avg_latency_ms, 2),
                            "timestamp": datetime.now(UTC).isoformat(),
                        }
                    )

        current = threading.current_thread()
        for part in stopped:
            if part.worker is not current:
                part.worker.join(timeout=1.0)

        return len(stopped)

    def wait_until_idle(self, timeout: float = 5.0) -> bool:
        deadline = time.monotonic() + max(0.05, float(timeout))
        with self._idle_cond:
            while self._pending_jobs > 0:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._idle_cond.wait(timeout=remaining)
            return True

    def get_metrics(self, include_company_details: bool = False) -> dict[str, Any]:
        _ = include_company_details  # Strictly aggregate operational telemetry (zero tenant PII)
        with self._lock:
            total_depth = sum(p.q.qsize() for p in self._partitions)
            avg_latency_ms = self._avg_latency_locked()
            return {
                "running": self._running,
                "auto_dispatch_enabled": self._auto_dispatch_enabled,
                "active_queues": len(self._partitions),
                "min_queues": self._min_queues,
                "max_queues": self._max_queues,
                "total_depth": total_depth,
                "total_dispatched": self._total_dispatched,
                "total_relayed": self._total_relayed,
                "total_failed": self._total_failed,
                "total_dead_lettered": self._total_dead_lettered,
                "scale_up_count": self._scale_up_count,
                "scale_down_count": self._scale_down_count,
                "avg_latency_ms": round(avg_latency_ms, 2),
                "queues": [
                    {
                        "queue_id": p.queue_id,
                        "depth": p.q.qsize(),
                        "processed": p.processed_count,
                        "busy": p.busy,
                    }
                    for p in self._partitions
                ],
                "recent_scale_events": list(self._recent_scale_events),
            }

    def _worker_loop(self, partition: _QueuePartition) -> None:
        while True:
            try:
                job = partition.q.get(timeout=0.1)
            except queue.Empty:
                if partition.stop_event.is_set():
                    break
                with self._lock:
                    should_rebalance = len(self._partitions) > self._min_queues
                if should_rebalance:
                    self.rebalance_idle()
                continue

            if job is None:
                partition.q.task_done()
                break

            company_slug, event_id, enqueued_monotonic, job_request_id = job
            with self._lock:
                partition.busy = True
                partition.last_active_monotonic = time.monotonic()
                processor = self._processor

            relayed = 0
            failed = 0
            dead_lettered = 0
            with bind_request_context(request_id=job_request_id, company_slug=company_slug):
                try:
                    try:
                        result = processor(company_slug, event_id)
                        relayed = int(result.get("relayed_count", 0))
                        failed = int(result.get("failed_count", 0))
                        dead_lettered = int(result.get("dead_lettered_count", 0))
                    except Exception:
                        failed = 1
                        logger.warning(
                            "Outbox worker %s failed processing event for company=%s",
                            partition.queue_id,
                            company_slug,
                            exc_info=True,
                        )
                    else:
                        try:
                            if relayed > 0:
                                notification_hub.publish_tenant(
                                    company_slug,
                                    "outbox.relayed",
                                    "Outbox Event Delivered",
                                    (
                                        f"Relayed {relayed} transactional outbox event(s) "
                                        f"via {partition.queue_id}."
                                    ),
                                    severity="success",
                                    metadata={
                                        "relayed_count": relayed,
                                        "queue_id": partition.queue_id,
                                        "event_id": event_id,
                                    },
                                )
                            if dead_lettered > 0:
                                notification_hub.publish_tenant(
                                    company_slug,
                                    "outbox.dead_lettered",
                                    "Outbox Event Dead-Lettered",
                                    (
                                        f"{dead_lettered} outbox event(s) exhausted retry attempts "
                                        "and moved to dead-letter queue."
                                    ),
                                    severity="error",
                                    metadata={
                                        "dead_lettered_count": dead_lettered,
                                        "queue_id": partition.queue_id,
                                        "event_id": event_id,
                                    },
                                )
                        except Exception:
                            logger.warning(
                                "Outbox worker %s notification publish failed for company=%s",
                                partition.queue_id,
                                company_slug,
                                exc_info=True,
                            )
                finally:
                    finished = time.monotonic()
                    latency_ms = max(0.0, (finished - enqueued_monotonic) * 1000.0)
                    with self._idle_cond:
                        partition.busy = False
                        partition.processed_count += 1
                        partition.last_active_monotonic = finished
                        self._latency_samples_ms.append(latency_ms)
                        self._total_relayed += relayed
                        self._total_failed += failed
                        self._total_dead_lettered += dead_lettered
                        self._pending_jobs = max(0, self._pending_jobs - 1)
                        partition.q.task_done()
                        if self._pending_jobs == 0:
                            self._idle_cond.notify_all()


dynamic_outbox_queue = DynamicOutboxQueueManager()
