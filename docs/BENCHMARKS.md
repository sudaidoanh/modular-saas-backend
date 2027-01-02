# Performance Benchmarks & Capacity Sizing (`4 vCPU / 8 GB RAM`)

Evidence-backed load testing across the full multi-tenant stack (**FastAPI + PostgreSQL 16 Primary & Streaming Replica + 27-Table `FORCE RLS` + Redis 7 + Dynamic Outbox Workers + WebSockets**), including real production defects caught under load and verified fixed.

---

## 1. Optimization Impact — Baseline vs Production-Hardened Stack

| Metric | Baseline (1 Worker, Default Pool `5+10`, No Redis, Single PG) | Hardened (`4` Workers, Tuned Pools, Read Replica + Redis 7, `4 vCPU / 8 GB` Cgroup) | Improvement |
| :--- | :--- | :--- | :--- |
| **Hot Cached Reads** (`/api/public/portal`, `/api/auth/me`) | ~99 RPS peak (`C=25`) | **400.86 RPS** (`C=25`, p95 `163.5 ms`, **99.85%** Redis cache hit) | **+305% throughput** |
| **Multi-Tenant DB Reads** (Dashboard, Products, Audit + `FORCE RLS`) | 99.02 RPS (`C=25`, p95 `351.9 ms`) | **134.13 RPS** (`C=50`, 0% err, routed to 0-lag Replica) | **+35% RPS · ~100% read offload from Primary** |
| **Multi-Tenant Primary Writes** (`POST` + `FORCE RLS` + `Idempotency-Key` + Audit) | 94.60 RPS (`C=20`, p95 `264.5 ms`) | **126.50 RPS** (`C=10`, p95 `137.1 ms`) · **125.14 RPS** (`C=25`, 0% err) | **+34% write RPS** |
| **Dynamic Outbox Relay** (auto-scale `1 -> 8` queues/worker) | 7.60 events/s (50/50 `sent`) | **114.03 events/s** (200/200 `sent` in `1.754 s`) | **15× faster drain** |
| **WebSocket Multi-Node Fan-Out** | 50 sockets in-memory (single process only) | **500/500 sockets**, **3,200/3,200 (`100%`)** fan-out via Redis Pub/Sub, **p95 `32.6 ms`**, **3,024.6 frames/s**, **0 cross-tenant leaks** | **10× sockets + horizontal multi-worker fan-out** |
| **Async Jobs Enqueue Concurrency** | 8.33% HTTP 500 + silent lost updates (`LocalQueueAdapter` race) | **202.52 RPS** (0% HTTP 500) + **100/100** multi-process zero-loss verified in PR #32 | **Eliminated P0 data loss** |
| **Cross-Tenant / Cross-Realm Leaks** | **0** | **0** (across 4,905 HTTP requests + 500 concurrent WebSockets) | **100% isolation preserved** |

---

## 2. Hard Cgroup Hardware Allocation (`4.00 vCPU / 8.00 GB RAM`, No Swap)

Every container was pinned with strict Docker cgroups (`--cpus`, `--memory`, `--memory-swap == --memory`):

| Container | Role | CPU Limit | RAM Limit | Observed Peak RAM |
| :--- | :--- | ---: | ---: | ---: |
| `msb_api` | FastAPI + Uvicorn **4 workers** (`uvloop`, `httptools`) | `2.00 vCPU` | `2.00 GB` | `507.5 MiB` (`24.8%`) |
| `msb_postgres` | PostgreSQL 16 **Primary** (Writes + `FORCE RLS`) | `1.00 vCPU` | `2.50 GB` | `148.4 MiB` (`5.8%`) |
| `msb_postgres_replica` | PostgreSQL 16 **Hot Standby Replica** (Read-only, 0 lag) | `0.75 vCPU` | `2.50 GB` | `79.3 MiB` (`3.1%`) |
| `msb_redis` | Redis 7 (TTL Cache + Lua Rate Limiter + WS Pub/Sub) | `0.25 vCPU` | `1.00 GB` | `9.4 MiB` (`0.9%`) |
| **Total Stack** | **Full Multi-Tenant SaaS Backend** | **`4.00 vCPU`** | **`8.00 GB`** | **`~745 MiB` (`9.3%`)** |

---

## 3. Detailed Capacity Curves (0% Error Across All 4,905 HTTP Requests)

### 3.1 HTTP Throughput & Latency Ramp

| Workload | Concurrency | RPS | p50 (ms) | p95 (ms) | p99 (ms) | Errors |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **Hot Cached Read** (Redis 99.85% hit) | `C = 25` | **400.86** | 43.7 | **163.5** | 267.6 | `0` |
| Hot Cached Read | `C = 50` | 242.46 | 127.2 | 538.9 | 965.0 | `0` |
| Hot Cached Read | `C = 100` | 169.91 | 401.1 | 1,512.3 | 2,217.7 | `0` |
| **Mixed Replica Read** (Dashboard / Products / Audit) | `C = 25` | **133.25** | 145.3 | **425.1** | 604.8 | `0` |
| Mixed Replica Read | `C = 50` | **134.13** | 250.8 | 872.0 | 1,253.1 | `0` |
| Mixed Replica Read | `C = 200` | **133.92** | 933.9 | 3,230.2 | 3,587.0 | `0` |
| **Primary Write** (Kanban + RLS + Idempotency + Audit) | `C = 10` | **126.50** | 73.8 | **137.1** | 152.3 | `0` |
| Primary Write | `C = 25` | **125.14** | 153.3 | **393.4** | 448.8 | `0` |
| Primary Write | `C = 100` | 113.35 | 582.0 | 1,265.9 | 1,333.2 | `0` |

### 3.2 WebSocket Multi-Worker Redis Pub/Sub Scaling

| Concurrent Sockets | Connected | Handshake p95 | Fan-Out Delivered | Fan-Out p95 | Throughput | `msb_api` RAM | Cross-Tenant Leaks |
| ---: | :---: | ---: | :---: | ---: | ---: | ---: | ---: |
| `100` | 100 / 100 | `110.6 ms` | 640 / 640 (`100%`) | `14.7 ms` | `697.9 frames/s` | `463.9 MiB` | `0` |
| `250` | 250 / 250 | `116.5 ms` | 1,600 / 1,600 (`100%`) | `24.0 ms` | `1,614.5 frames/s` | `491.6 MiB` | `0` |
| `500` | 500 / 500 | `148.1 ms` | 3,200 / 3,200 (`100%`) | **`32.6 ms`** | **`3,024.6 frames/s`** | `507.5 MiB` | **`0`** |

### 3.3 Read/Write Separation & Pool Telemetry Verification
- **During Mixed Replica Reads (`C=25..200`):** Primary `msb_postgres` stayed at **2 total / 1 active connection**, while `msb_postgres_replica` served **100% of read queries** (peak `15` connections / `2` active).
- **Optimistic Lock Contention (`version_lock` 12-way concurrent write):** Exactly **1 × `200 OK`** and **11 × `409 Conflict`**, zero lost updates.
- **Idempotency Replay (`C=20, N=60`):** **60/60** exact `Idempotency-Replayed: true` hits with `distinct_ids = 1`.

---

## 4. Real Defects Caught by Load Testing & Verified Fixed

Load testing uncovered **3 real concurrency defects** that unit tests alone did not catch — all traced via `X-Request-ID`, fixed, and locked with multi-thread / multi-process regression tests:

1. **P0 `LocalQueueAdapter` Intra-Process Race (Baseline Load Test → Fixed in PR #29):**
   - Concurrent `C=8` export enqueues caused `8.33%` HTTP 500 (`JSONDecodeError`) and silent lost updates on unguarded JSON queue writes.
   - **Fix:** Added per-path locking and atomic temp-file `os.replace()`.
2. **Multi-Worker Startup DDL Race (`--workers 4` Capacity Test → Fixed in PR #32):**
   - 4 Uvicorn workers booting concurrently raced on `REVOKE ALL ON TABLE company_*.alembic_version`, triggering PostgreSQL `InternalError: tuple concurrently updated`.
   - **Fix:** Added `BOOTSTRAP_ON_STARTUP` env flag, 64-bit `NullPool` PostgreSQL advisory lock (`owner_advisory_lock(blocking=True)`), and `has_table_privilege()` idempotency guard in `alembic/env.py`.
3. **Cross-Process Local Queue Overwrite (`--workers 4` Capacity Test → Fixed in PR #32):**
   - Intra-process `threading.RLock()` did not serialize 4 separate OS worker processes (`4/20` lost messages).
   - **Fix:** Added cross-platform OS file locking (`fcntl.flock` / `msvcrt.locking`) in isolated SHA-256 `_locks/` directories + Cluster-safe `{lane}` hash-tagged `RedisQueueAdapter` (`QUEUE_BACKEND=local|redis|auto`), verified by a real 4-OS-process `spawn` test (`100/100` zero loss).

---

## 5. Recommended Production Sizing (`4 vCPU / 8 GB RAM`)

Because RAM usage peaked at only `~745 MiB` (`9.3%`), CPU on `msb_api` is the primary bottleneck. Recommended allocation for ~2,000–5,000 concurrent users (~100–350 mixed RPS):

```env
# API Container: 2.5 vCPU / 2.5 GB RAM (4 Uvicorn workers)
BOOTSTRAP_ON_STARTUP=false          # Run migration_cli once as a pre-deploy Job
QUEUE_BACKEND=redis                 # Cluster-safe RedisQueueAdapter (or SQS / Service Bus)

# Connection pools per worker (4 workers => max 100 Primary + 140 Replica < max_connections=200)
DB_POOL_SIZE=10
DB_MAX_OVERFLOW=15
DB_READ_POOL_SIZE=15
DB_READ_MAX_OVERFLOW=20
DB_OWNER_POOL_SIZE=3
DB_OWNER_MAX_OVERFLOW=5
DB_ADMIN_POOL_SIZE=2
DB_ADMIN_MAX_OVERFLOW=3

# Redis (0.25 vCPU / 1 GB RAM) & Dynamic Outbox
REDIS_MAX_CONNECTIONS=50
OUTBOX_MIN_QUEUES=1
OUTBOX_MAX_QUEUES=8
```
