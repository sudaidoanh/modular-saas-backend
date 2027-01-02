# Modular Enterprise SaaS Backend

[![CI](https://img.shields.io/badge/CI-AST_Gate_%C2%B7_Ruff_%C2%B7_Mypy_%C2%B7_Pytest_%C2%B7_Docker-053758?style=flat-square)](./.github/workflows/ci.yml)
[![FastAPI](https://img.shields.io/badge/FastAPI-Python_3.13-009688?style=flat-square&logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com)
[![PostgreSQL](https://img.shields.io/badge/PostgreSQL_16-Schema%2BFORCE_RLS-336791?style=flat-square&logo=postgresql&logoColor=white)](https://www.postgresql.org)
[![Redis](https://img.shields.io/badge/Redis_7-Cache_%C2%B7_Lua_RateLimit_%C2%B7_PubSub-DC382D?style=flat-square&logo=redis&logoColor=white)](https://redis.io)

Multi-tenant enterprise SaaS platform built with **100% Strict Clean Architecture**, **Strict Modular Monolith** isolation, and **SQLAlchemy 2.0 ORM** — pairing with [`modular-saas-frontend`](https://github.com/sudaidoanh/modular-saas-frontend).

> **22 Isolated Bounded Contexts** · **251 Files / 0 AST Violations** · **27-Table `FORCE RLS`** · **362 Passing Tests** · **400+ RPS (4 vCPU / 8 GB RAM)**

---

## System Architecture at a Glance

> Want the **Mind Map**, **Order-to-Ledger Business Flow**, **3-Layer Tenant Isolation Vault**, and **Inside-a-Module Clean Architecture Diagram**? See [**`docs/PROJECT_OVERVIEW_VISUAL.md`**](./docs/PROJECT_OVERVIEW_VISUAL.md).

```mermaid
flowchart TB
    Users["Users · End Customers · Company Teams · Platform Operators"]
    GW["Edge Gateway (Trusted X-Request-ID)"]
    FE["Frontend · React Router v7 SSR + Mantine UI"]

    subgraph API["Backend API — FastAPI Strict Modular Monolith (22 Isolated Modules)"]
        direction LR
        P["Platform Control Plane\nPlans · Companies · 1% Billing\nPayments · Support Kanban"]
        O["Organization Core\nBranches · RBAC · Workspace UI\nKanban · Chat · Audit · Outbox · JIT"]
        M["7 Business Modules\nCommerce · Inventory · Accounting\nHRM · Lookup · Blog · Async Jobs"]
        P <-->|"public.py"| O
        O <-->|"public.py"| M
        P <-->|"public.py"| M
    end

    subgraph Infra["Data, Cache, Workers & Real-Time"]
        direction LR
        PGW[("PostgreSQL 16 Primary\nWrites + Alembic DDL")]
        PGR[("PostgreSQL 16 Replica\nRead-Only Queries")]
        RED[("Redis 7\nCache · Rate Limit · Pub/Sub · Queue")]
        WK["Workers & WebSockets\nOutbox · CSV Jobs · 1% Billing · Live WS"]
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

---

## Engineering Highlights

| Area | What's Built & Enforced | Deep Dive |
| :--- | :--- | :--- |
| **100% Strict Clean Architecture** | Pure zero-framework `domain/` (`entities`, `rules`, `ports`), 100% DIP in `application/` (`ARCH504`), factory-only `wiring.py` Composition Roots (`<= 80L`, `ARCH802`), and zero-SQLAlchemy `public.py` gateways (`TransactionHandle`, strict `ARCH905`). | [`docs/DOMAINS.md`](./docs/DOMAINS.md) · [`check_architecture.py`](./scripts/check_architecture.py) |
| **Strict Modular Monolith** | 22 bounded contexts isolated via `ARCH901`–`ARCH905` (zero cross-module internal imports, 43 single-owner SQLAlchemy 2.0 ORM models, zero raw SQL in business repos) — ready to extract any module to a microservice. | [`docs/PROJECT_OVERVIEW_VISUAL.md`](./docs/PROJECT_OVERVIEW_VISUAL.md) |
| **3-Layer Tenant Isolation** | Per-company PostgreSQL schema (`company_<slug>`) + restricted `app_runtime` (`NOBYPASSRLS`) + **27-table `FORCE ROW LEVEL SECURITY`**, verified live at `GET /api/admin/isolation-proof`. | [`docs/SECURITY_OWASP_AUDIT.md`](./docs/SECURITY_OWASP_AUDIT.md) |
| **Interlocking Business Flows** | Real-world domain coupling: `Commerce` orders atomically reserve branch `Inventory`, verify HMAC `Payments` with idempotency, post balanced `Accounting` journals (`Debit == Credit`), accrue **1% monthly `Billing`**, and emit `Audit` + `Outbox` + WebSocket alerts. | [`docs/PROJECT_OVERVIEW_VISUAL.md`](./docs/PROJECT_OVERVIEW_VISUAL.md) |
| **Scale & Multi-Worker Ready** | Primary/Replica read-write split, Redis TTL cache with deferred post-commit invalidation, atomic Lua sliding-window rate limiter, multi-node WS Pub/Sub, Cluster-safe `RedisQueueAdapter`, OS file-locked local queue, and 64-bit PostgreSQL advisory startup locks. | [`docs/BENCHMARKS.md`](./docs/BENCHMARKS.md) · [`docs/OPERATIONS_GUIDE.md`](./docs/OPERATIONS_GUIDE.md) |
| **Observability & Operations** | Fail-closed gateway-owned `X-Request-ID` tracing (`GET /api/admin/audit/trace/{request_id}`), 9-branch multi-tenant **Alembic** migrations (`msb_owner`), JIT read-only maintenance accounts, and hardened non-root Kubernetes manifests (`deploy/k8s/`). | [`docs/OPERATIONS_GUIDE.md`](./docs/OPERATIONS_GUIDE.md) |

---

## Quick Start & CI Verification

```bash
# Start PostgreSQL 16 (Primary + Replica), Redis 7, Mailpit & API
docker compose up -d --build

# Run the full local CI gate (AST Architecture Gate + Lint + Typecheck + 362 Tests)
python scripts/check_architecture.py && ruff format --check . && ruff check . && mypy app scripts/check_architecture.py && pytest -q
```

<details>
<summary><strong>Common Operations (Alembic, Workers & Kubernetes)</strong></summary>

```bash
# Inspect all 9 independent Alembic branch heads & run migrations
alembic heads
python -m app.shared_kernel.infrastructure.db.migration_cli --status

# Run background workers (Outbox relay / Monthly 1% billing close)
python -m app.organization.audit.application.outbox_worker_cli
python -m app.platform.billing.application.monthly_close_cli

# Deploy to Kubernetes (see deploy/k8s/secret.example.yaml first)
kubectl apply -k deploy/k8s
```

Full runbooks live in [`docs/OPERATIONS_GUIDE.md`](./docs/OPERATIONS_GUIDE.md).

</details>

---

## Documentation Map

- [**Visual Project Guide (Mind Map & Block Diagrams)**](./docs/PROJECT_OVERVIEW_VISUAL.md) — 60-second human-friendly tour of the entire platform.
- [**Performance Benchmarks & Capacity Sizing (`4 vCPU / 8 GB RAM`)**](./docs/BENCHMARKS.md) — Load-test curves, Primary/Replica offload proof, 500-socket WS fan-out, and multi-worker defects caught & fixed.
- [**Architecture Decision Records (`docs/adr/`)**](./docs/adr/README.md) — Trade-off rationale for 3-layer RLS, Modular Monolith + AST Gate, Gateway `X-Request-ID`, and Post-Commit Redis Caching.
- [**Domain Matrix & Clean Architecture AST Rules**](./docs/DOMAINS.md) — All 22 bounded contexts, K8s workloads, and `ARCH001`–`ARCH905` gate reference.
- [**Production Operations & Deployment Guide**](./docs/OPERATIONS_GUIDE.md) — Multi-tenant Alembic CLI, multi-worker tuning, gateway tracing, and K8s deploy.
- [**OWASP Top 10 Security Audit**](./docs/SECURITY_OWASP_AUDIT.md) — Isolation, auth realm separation, HMAC webhooks, idempotency, and optimistic locking (`version_lock`).
