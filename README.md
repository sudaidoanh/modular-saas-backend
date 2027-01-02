# Modular Enterprise SaaS Backend (`modular-saas-backend`)

[![Backend CI](https://img.shields.io/badge/CI-AST_Arch_Gate_%C2%B7_Ruff_%C2%B7_Mypy_%C2%B7_Pytest_%C2%B7_Docker-053758?style=flat-square)](./.github/workflows/ci.yml)
[![FastAPI](https://img.shields.io/badge/FastAPI-Python_3.13-009688?style=flat-square&logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com)
[![PostgreSQL](https://img.shields.io/badge/PostgreSQL_16-Schema%2BFORCE_RLS-336791?style=flat-square&logo=postgresql&logoColor=white)](https://www.postgresql.org)

Standalone **Modular Multi-Tenant Enterprise SaaS Backend** (**100% Strict Clean Architecture + Strict Modular Monolith + DDD + 100% SQLAlchemy 2.0 ORM**) supporting:
- **Platform Operator Control Plane:** Manage Companies, Subscription Plans (`Starter`, `Growth`, `Enterprise`), A-La-Carte Module Entitlements, **Automated 1% Monthly GMV Commission & Anniversary Billing**, Unified Payment Gateway & Webhook Idempotency, and Cross-Realm Support Tickets / Ops Chat.
- **Organization Core:** Self-managed **Branches (`chi nhánh`)** respecting plan limits, scoped RBAC (`platform_admin`, `company_owner`, `branch_manager`, `accountant`, `seller`, `customer_service`), **Tenant Kanban & Internal Messaging**, **JIT Read-Only Maintenance Tracing**, **Customer Portal** (OTP auth & order tracking), **System-Wide Audit Logs & Transactional Outbox + WebSockets**, and 3-layer PostgreSQL isolation (`company_<slug>` + `app_runtime NOBYPASSRLS` + **27-table `FORCE ROW LEVEL SECURITY`**).
- **Interlocking Composable Modules:**
  - **Commerce** (branch-scoped catalog, orders, refunds → auto posts Accounting double-entry + 1% commission accrual)
  - **Inventory** (per-branch stock balances, non-negative enforcement, inter-branch transfers, movement ledger)
  - **Accounting** (Chart of Accounts, strict balanced Double-Entry Journals `Debit == Credit`, Period Locks & Trial Balance / P&L / Balance Sheet)
  - **HRM** (branch-scoped employee directory & monthly payroll runs)
  - **Paid Lookup** (end-user pay-per-query verification service settled via Payment Engine + Accounting)
  - **Blog / CMS** (SEO bilingual articles embedded into the Company public portal)
  - **Async Jobs** (Dual-Cloud `local` / `aws_floci` / `azure_floci` CSV Import/Export + Worker + DLQ)

## Visual Quick Tour (Understand in 60 Seconds)

> For the full visual walkthrough — including the **Order-to-Ledger Business Flow**, **3-Layer Multi-Tenant Vault Diagram**, and **Inside-a-Module Clean Architecture Anatomy** — see [`docs/PROJECT_OVERVIEW_VISUAL.md`](./docs/PROJECT_OVERVIEW_VISUAL.md).

### Mind Map — What Does This Platform Do?

```mermaid
mindmap
  root((Modular Enterprise SaaS))
    Who Uses It
      Platform Operator
        Plans, companies & 1% monthly billing
        Cross-realm support Kanban
      Company Admin & Staff
        Multi-branch ops & custom storefront
        Pick only needed modules
      End Customers
        Storefront, Email OTP & order tracking
      Temp Maintenance Tech
        Time-boxed read-only log tracing
    Business Modules
      Commerce & Branch Inventory
      Double-Entry Accounting (Dr = Cr)
      HRM & Monthly Payroll
      Paid Lookup & Blog CMS
      Kanban, Internal Chat & Async CSV Jobs
    Safety & Scale
      3-Layer Isolation (Schema + NOBYPASSRLS + 27-table FORCE RLS)
      Primary Write + 0-Lag Read Replica
      Redis Cache, Lua Rate Limit, WS Pub/Sub & Queue
      Gateway-Owned X-Request-ID Tracing
    Code Architecture
      Strict Modular Monolith (22 modules via public.py)
      100% Strict Clean Architecture (Zero-Framework Domain + DIP)
      Automated CI AST Gate (251 files, 0 violations)
```

### System Block Diagram — How All Moving Parts Connect

```mermaid
flowchart TB
    Users["Users\nEnd Customers · Company Teams · Platform Operators"]
    GW["Edge Gateway\nTrusted X-Request-ID"]
    FE["Frontend Web App\nReact Router v7 SSR · Mantine UI · VI/EN"]

    subgraph API["Backend API — FastAPI Strict Modular Monolith (22 Modules)"]
        direction LR
        P["Platform Control Plane\nPlans · Companies · 1% Billing\nPayments · Support Kanban"]
        O["Organization Core\nBranches · RBAC · Workspace UI\nKanban · Chat · Audit · Outbox · JIT"]
        M["7 Business Modules\nCommerce · Inventory · Accounting\nHRM · Lookup · Blog · Async Jobs"]
        P <-->|"public.py"| O
        O <-->|"public.py"| M
        P <-->|"public.py"| M
    end

    subgraph Data["Data, Cache, Workers & Real-Time"]
        direction LR
        PGW[("PostgreSQL 16 Primary\nWrites + Alembic Migrations")]
        PGR[("PostgreSQL 16 Replica\nRead-Only Queries")]
        RED[("Redis 7\nCache · Rate Limit · Pub/Sub · Queue")]
        WK["Workers & WebSocket Hub\nOutbox · CSV Jobs · Monthly Billing · Live WS"]
    end

    Users --> GW --> FE & API
    FE -->|"SSR & REST/WS"| API
    API -->|"Write TX"| PGW
    API -->|"Read-Only TX"| PGR
    PGW -.->|"WAL Streaming"| PGR
    API <--> RED
    API <--> WK
    WK <--> PGW & RED
```

## 100% Strict Clean Architecture, Strict Modular Monolith & SQLAlchemy 2.0 ORM

All bounded contexts across `app/platform/`, `app/organization/`, and `app/modules/` (plus `app/shared_kernel/` and `app/bootstrap/seed.py`) enforce **100% Dependency Inversion (Strict Clean Architecture)**, **Strict Modular Monolith isolation**, and **100% SQLAlchemy 2.0 ORM** (`43` declarative models):

- **Pure Domain & Ports (`domain/{ports,entities,rules}.py`):** Framework-free domain entities, invariants, and `Protocol` ports (`ARCH701`–`ARCH702`). Every `application/` service and use case depends strictly on ports — zero `*.infrastructure*` or `*.wiring*` imports (`ARCH504`, with the exact 4-file `APPLICATION_CLI_WIRING_ALLOWLIST` for K8s worker CLIs).
- **Per-Module Composition Root (`wiring.py` — `module_wiring`, `<= 80L`, `ARCH802`):** Factory-only Composition Root assembling concrete `infrastructure/` adapters into `application/` services for routers, CLIs, and `public.py` (forbids classes, FastAPI, Pydantic, `sqlalchemy`, and DB session/engine/package/wildcard imports).
- **`public.py` (`module_public_gateway` — strict `ARCH905`):** The **only** permitted cross-module entrypoint. Returns pure Python DTOs/dataclasses/dicts/primitives (zero `sqlalchemy`, `shared_kernel.infrastructure.db.*`, ORM models, FastAPI, Pydantic, or raw SQL), accepts optional opaque `conn: TransactionHandle | None = None` (narrowed fail-closed via `narrow_connection(conn)` inside repositories) for multi-module atomic transactions, resolves adapters lazily via `wiring.py`, and provides batch lookup helpers (`get_branches_by_ids`, `get_users_by_ids`, `get_products_by_ids`, `get_branch_stock_map`) to prevent N+1 queries.
- **`infrastructure/models.py` (`infrastructure_models`):** Single-owner SQLAlchemy 2.0 declarative ORM models built on `ControlBase` (`schema="public"`) and `TenantBase` (`schema="tenant"`, translated dynamically per transaction via `schema_translate_map={"tenant": safe_schema}` inside `company_session()` alongside `SET LOCAL search_path` + `FORCE RLS`). Zero cross-module ORM imports and zero runtime `create_all()` (schema DDL is exclusively owned by Alembic).
- **Automated AST Architecture Gate (`scripts/check_architecture.py`):** Zero-dependency static AST gate enforced in CI (`Architecture & File-Role Gate`) and `tests/ops/test_architecture_rules.py` + `tests/ops/test_clean_architecture_foundation.py` across 100% of `app/`:
  - `ARCH001`–`ARCH801`: Strict file-role classification, line budgets (`router`/`schemas` `<= 260L`, `validators` `<= 180L`, `wiring.py` `<= 80L`), Clean Architecture layer boundaries, and fail-closed `admin_transaction()` / `owner_transaction()` allowlists.
  - `ARCH504`: Global 100% DIP lock — forbids `*.infrastructure*` and `*.wiring*` imports in all `application/` files across `modules`, `organization`, and `platform` (4-file `APPLICATION_CLI_WIRING_ALLOWLIST` permits own `build_*` only).
  - `ARCH802`: Strict `module_wiring` Composition Root contract (factory functions only; zero classes, frameworks, `sqlalchemy`, or DB session/engine/package imports).
  - `ARCH901`: Strict repo-wide module isolation (only own context, `app.shared_kernel.*`, or `app.<group>.<other>.public` may be imported — blocks absolute, relative, and package-level cross-module leaks).
  - `ARCH902`: Zero `app/shared_kernel/**` reverse dependencies (`gateway_registry.py` ports are wired at startup in `app/bootstrap/app_factory.py`).
  - `ARCH903`: Zero runtime -> `app.bootstrap.*` imports.
  - `ARCH904`: Zero `sqlalchemy.text(...)` or `exec_driver_sql(...)` in all business repositories, ORM models, `shared_kernel` repositories, and `app/bootstrap/seed.py` (sole allowlist: `app/organization/isolation/infrastructure/repository.py` for PostgreSQL `pg_class`/`SAVEPOINT` RLS proof).
  - `ARCH905`: Strict `public.py` gateway contract across 100% of `app/` (forbids FastAPI, Pydantic, `sqlalchemy`, `shared_kernel.infrastructure.db.*`, raw SQL, ORM `models.py`, and `ControlBase`/`TenantBase` ORM classes).

See [`docs/DOMAINS.md`](./docs/DOMAINS.md) and [`.gemini/rules/backend-ddd.md`](./.gemini/rules/backend-ddd.md) for full domain classification, the File-Role Clean Architecture Matrix, and Kubernetes deployment topology (`Deployment/msb-api`, `Deployment/msb-worker`, `Job/msb-migration`, `CronJob/msb-monthly-billing`).

## Production Operations & Scale

### 27-Table `FORCE ROW LEVEL SECURITY`
Every tenant schema (`company_<slug>`) enforces 3-layer isolation across all **27 tenant tables** (core workspace + all 7 composable modules): dedicated schema `search_path`, restricted `app_runtime` (`NOBYPASSRLS`) role, and PostgreSQL `FORCE ROW LEVEL SECURITY`. Verify live at `GET /api/admin/isolation-proof`.

### Multi-Tenant Alembic Migrations (`alembic` & `migration_cli`)
Schema evolution is managed by **Alembic** across independent revision branches (`control` on `public`, `company` core tables on `company_<slug>`, and 7 a-la-carte `module_*` branches), executing tenant DDL fail-closed as `msb_owner` with zero `app_runtime` privileges on `alembic_version` and synced with `public.schema_migration_history`:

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

### Audit & Transactional Outbox Worker (`outbox_worker_cli`)
Domain mutations record tenant-scoped `audit_logs` and enqueue durable `outbox_events` inside the same database transaction. The outbox relay worker claims pending events using `FOR UPDATE SKIP LOCKED` with retry and dead-letter handling:

```bash
python -m app.organization.audit.application.outbox_worker_cli
```

### Gateway-Owned `request_id` Distributed Tracing
Request correlation IDs are strictly **Gateway/Edge-owned** (fail-closed) rather than accepted from untrusted browser clients:
- The backend accepts upstream correlation headers **only** when `TRUST_GATEWAY_REQUEST_ID=true` and the ingress peer IP matches `TRUSTED_GATEWAY_IPS` (exact IPs, CIDRs, or `*`), checking `GATEWAY_REQUEST_ID_HEADERS` in priority order: `X-Request-ID`, `X-Correlation-ID`, `CF-Ray`, `X-Amzn-Trace-Id`.
- Requests from untrusted peers (or without a valid gateway header) receive a backend-generated UUID4 (`request_id_source="generated"`). The authoritative `X-Request-ID` is echoed on all HTTP responses (including 4xx/5xx error JSON bodies) and exposed via `Access-Control-Expose-Headers: X-Request-ID` for frontend diagnostics and `GET /api/admin/audit/trace/{request_id}`.
- **Edge Gateway examples:**
  - **NGINX:** `proxy_set_header X-Request-ID $request_id;` (strip untrusted browser headers before setting).
  - **Cloudflare:** Automatically injects `CF-Ray` (or configure Transform Rule to set `X-Request-ID`).
  - **Envoy / Kong / AWS ALB:** Propagate `X-Request-ID`, `X-Correlation-ID`, or `X-Amzn-Trace-Id` from trusted VPC/cluster CIDRs configured in `TRUSTED_GATEWAY_IPS`.

### Kubernetes Deployment (`deploy/k8s/`)
Production Kustomize manifests live in `deploy/k8s/` (non-root UID `10001`, dropped Linux capabilities, explicit CPU/memory limits, `/api/health/live` & `/api/health/ready` probes, `ALLOW_SANDBOX_OTP_HINT: "false"`, and `0 0 1 * *` monthly billing CronJob):

```bash
# 1. Provision real credentials into Secret/msb-secrets (see deploy/k8s/secret.example.yaml — NEVER commit real secrets)
# 2. Apply namespace, config, migration job, API, worker, billing CronJob, and TLS Ingress:
kubectl apply -k deploy/k8s
```

## Quick Start & CI Verification

```bash
docker compose up -d --build
# Local strict CI gates (including AST File-Role & Modular Monolith Gate):
python scripts/check_architecture.py && ruff format --check . && ruff check . && mypy app scripts/check_architecture.py && pytest -v && docker build -t modular-saas-backend:local .
```
