# ADR-004: Primary/Replica Read-Write Split & Deferred Post-Commit Redis Cache Invalidation

**Status:** Accepted

## Context
Baseline single-node load tests revealed that hot control-plane lookups (`public.companies`, `public.users`, `workspace_ui_configs`, and `/api/public/portal`) generated thousands of repetitive PostgreSQL queries per minute, while mixed read traffic shared the same connection pool and CPU budget as transactional writes.

## Options Considered
1. **Vertical scaling of a single PostgreSQL primary:** Simple, but wastes primary write capacity on read-heavy storefront and dashboard traffic.
2. **Immediate cache invalidation inside the DB transaction:** Risky — if `redis.delete(key)` runs *before* `COMMIT`, a concurrent reader can repopulate stale pre-commit data into Redis before the transaction commits (or an aborted transaction needlessly invalidates hot cache).
3. **Fail-Closed Read Replica + Deferred Post-Commit Cache Invalidation (Chosen):** Route read-only transactions (`control_read_session`, `company_read_only_session`, `owner_company_read_session` with `SET TRANSACTION READ ONLY`) to a hot-standby streaming replica, cache hot payloads in Redis 7 with short TTLs (`30–60s`), and buffer cache invalidations on `conn.info["pending_cache_invalidations"]` so Redis keys are purged **only after PostgreSQL `COMMIT` succeeds**.

## Decision
- Read engines (`APP_READ_DATABASE_URL`, `OWNER_READ_DATABASE_URL`) automatically fall back to Primary when unset (zero friction in local/CI environments) and enforce `transaction_read_only = on` fail-closed.
- `cache_service.invalidate_after_commit(conn, ...)` attaches invalidation keys to the active SQLAlchemy transaction and flushes them in `session.py` strictly after commit (and discards them on rollback).
- Redis is treated as fail-open for read caching (falls back cleanly to PostgreSQL if unavailable) and fail-safe for rate limiting / WS Pub/Sub.

## Consequences
- **Positive:** Achieved **400.86 RPS** on hot reads (**99.85%** Redis cache hit ratio) and offloaded **~100% of read queries** off the Primary onto the streaming replica under `4 vCPU / 8 GB RAM` load tests.
- **Trade-offs:** Asynchronous PostgreSQL streaming replication introduces ~1–5ms eventual consistency on read-after-write flows; mutating endpoints return authoritative write responses directly from Primary, and read-only sessions are reserved for queries that tolerate millisecond lag.
