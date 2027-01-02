# Production Operations & Deployment Guide (`modular-saas-backend`)

Detailed operational runbooks for Alembic multi-tenant migrations, background workers, multi-worker tuning, gateway-owned distributed tracing, and Kubernetes deployment.

---

## 1. Multi-Tenant Alembic Migrations (`alembic` & `migration_cli`)

Schema evolution is managed by **Alembic** across 9 independent revision heads (`control` on `public`, `company` core on `company_<slug>`, and 7 a-la-carte `module_*` branches). Tenant DDL executes fail-closed as `msb_owner` with zero `app_runtime` privileges on `alembic_version`, synced with `public.schema_migration_history`:

```bash
# Inspect all 9 independent Alembic branch heads (control, company, + 7 modules)
alembic heads

# Run control-plane migrations (msb_admin -> public)
alembic -x scope=control upgrade control@head

# Run company core & per-module migrations (msb_owner -> company_<slug>)
alembic -x scope=company -x schema=company_kuro_group upgrade company@head
alembic -x scope=company -x schema=company_kuro_group upgrade module_commerce@head
alembic -x scope=company -x schema=company_kuro_group current

# Kubernetes pre-deploy Job & operator JSON CLI (control + all active/suspended tenants)
python -m app.shared_kernel.infrastructure.db.migration_cli
python -m app.shared_kernel.infrastructure.db.migration_cli --status
python -m app.shared_kernel.infrastructure.db.migration_cli --heads
```

Platform operators can also inspect or trigger control-plane migrations via `GET /api/platform/migrations/status` and `POST /api/platform/migrations/run`.

---

## 2. Background Workers & Multi-Worker Configuration

### Transactional Outbox & Billing Workers
Domain mutations write tenant-scoped `audit_logs` and enqueue durable `outbox_events` in the same ACID transaction. Workers claim rows using `FOR UPDATE SKIP LOCKED`:

```bash
# Transactional outbox relay worker
python -m app.organization.audit.application.outbox_worker_cli

# Monthly 1% GMV commission close, anniversary billing & retention cleanup CLIs
python -m app.platform.billing.application.monthly_close_cli
python -m app.platform.billing.application.anniversary_billing_cli
python -m app.platform.billing.application.retention_worker_cli
```

### Multi-Worker & Scale Environment Variables
- `BOOTSTRAP_ON_STARTUP`: defaults to `true` (serialized across workers via a 64-bit PostgreSQL `NullPool` advisory lock); set `false` in Kubernetes API pods when `Job/msb-migration` runs pre-deploy.
- `APP_READ_DATABASE_URL` / `OWNER_READ_DATABASE_URL`: routes read-only transactions (`control_read_session`, `company_read_only_session`, `owner_company_read_session`) to the PostgreSQL hot-standby streaming replica.
- `REDIS_URL`: enables Redis TTL caching (with deferred post-commit invalidation), atomic Lua sliding-window rate limiting, and multi-node WebSocket Pub/Sub fan-out.
- `QUEUE_BACKEND`: `local` (default, cross-process OS file-locked queue), `redis` (Cluster-safe `{lane}` hash-tagged Lua queue), or `auto` (Redis when reachable, falling back to `local`).
- `DB_POOL_SIZE`, `DB_MAX_OVERFLOW`, `DB_READ_POOL_SIZE`, `DB_READ_MAX_OVERFLOW`: configurable SQLAlchemy connection pool sizing (live metrics exposed at `GET /api/health/ready`).

---

## 3. Gateway-Owned `X-Request-ID` Distributed Tracing

Correlation IDs are strictly **Gateway/Edge-owned** (fail-closed) rather than trusted from arbitrary browser clients:
- Upstream headers are accepted **only** when `TRUST_GATEWAY_REQUEST_ID=true` and the peer IP matches `TRUSTED_GATEWAY_IPS` (exact IPs, CIDRs, or `*`), checked in priority order: `X-Request-ID`, `X-Correlation-ID`, `CF-Ray`, `X-Amzn-Trace-Id`.
- Untrusted peers receive a backend-generated UUID4 (`request_id_source="generated"`). The authoritative `X-Request-ID` is echoed on all HTTP responses (including 4xx/5xx JSON bodies), stored across audit/outbox/jobs/ledger tables, and queryable via `GET /api/admin/audit/trace/{request_id}`.
- **Edge Gateway examples:**
  - **NGINX:** `proxy_set_header X-Request-ID $request_id;` (overwrite untrusted client headers).
  - **Cloudflare:** Automatically injects `CF-Ray` (or set `X-Request-ID` via Transform Rule).
  - **Envoy / Kong / AWS ALB:** Forward `X-Request-ID`, `X-Correlation-ID`, or `X-Amzn-Trace-Id` from trusted VPC/cluster CIDRs listed in `TRUSTED_GATEWAY_IPS`.

---

## 4. Kubernetes Deployment (`deploy/k8s/`)

Production Kustomize manifests in [`deploy/k8s/`](../deploy/k8s/) ship with non-root UID `10001`, dropped Linux capabilities, explicit CPU/memory limits, `/api/health/live` & `/api/health/ready` probes, `ALLOW_SANDBOX_OTP_HINT: "false"`, and a `0 0 1 * *` monthly billing CronJob:

```bash
# 1. Provision real credentials into Secret/msb-secrets (see deploy/k8s/secret.example.yaml — NEVER commit real secrets)
# 2. Apply namespace, config, migration job, API, worker, billing CronJob, and TLS Ingress:
kubectl apply -k deploy/k8s
```
