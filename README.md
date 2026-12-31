# Modular Enterprise SaaS Backend (`modular-saas-backend`)

[![Backend CI](https://img.shields.io/badge/CI-AST_Arch_Gate_%C2%B7_Ruff_%C2%B7_Mypy_%C2%B7_Pytest_%C2%B7_Docker-053758?style=flat-square)](./.github/workflows/ci.yml)
[![FastAPI](https://img.shields.io/badge/FastAPI-Python_3.13-009688?style=flat-square&logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com)
[![PostgreSQL](https://img.shields.io/badge/PostgreSQL_16-Schema%2BFORCE_RLS-336791?style=flat-square&logo=postgresql&logoColor=white)](https://www.postgresql.org)

Standalone **Modular Multi-Tenant Enterprise SaaS Backend** (**DDD + Clean Architecture**) supporting:
- **Platform Operator Control Plane:** Manage Companies, Subscription Plans (`Starter`, `Growth`, `Enterprise`), Module Entitlements, and **Automated 1% Monthly GMV Commission Billing** (netting refunds, issuing official monthly invoices due on the **1st of every month**).
- **Organization Core:** Self-managed **Branches (`chi nhánh`)** respecting plan limits, scoped RBAC (`platform_admin`, `company_owner`, `branch_manager`, `accountant`, `seller`, `customer_service`), **Customer Portal** (OTP auth & order tracking), **System-Wide Audit Logs & Transactional Outbox**, and 3-layer PostgreSQL isolation (`company_<slug>` + `app_runtime NOBYPASSRLS` + **22-table `FORCE ROW LEVEL SECURITY`**).
- **Interlocking Composable Modules:**
  - **Commerce** (branch-scoped catalog, orders, refunds → auto posts Accounting double-entry + 1% commission accrual)
  - **Inventory** (per-branch stock balances, non-negative enforcement, inter-branch transfers, movement ledger)
  - **Accounting** (Chart of Accounts, strict balanced Double-Entry Journals `Debit == Credit`, Trial Balance)
  - **HRM** (branch-scoped employee directory & payroll base)
  - **Paid Lookup** (end-user pay-per-query verification service settled via Payment Engine + Accounting)
  - **Blog / CMS** (SEO articles embedded into the Company public portal)
  - **Async Jobs** (Dual-Cloud `local` / `aws_floci` / `azure_floci` CSV Import/Export + Worker + DLQ)
- **Automated AST File-Role Architecture Gate (`scripts/check_architecture.py`):** Zero-dependency static AST gate enforced in CI (`Architecture & File-Role Gate`) and pytest across 100% of `app/`, guaranteeing strict `presentation/{router,schemas,validators}` -> `application` -> `domain` <- `infrastructure` boundaries, line budgets, and fail-closed `admin_transaction()` isolation.

See [`docs/DOMAINS.md`](./docs/DOMAINS.md) for full domain classification, the File-Role Clean Architecture Matrix, and Kubernetes deployment topology (`Deployment/msb-api`, `Deployment/msb-worker`, `Job/msb-migration`, `CronJob/msb-monthly-billing`).

## Production Operations & Scale

### 22-Table `FORCE ROW LEVEL SECURITY`
Every tenant schema (`company_<slug>`) enforces 3-layer isolation across all **22 tenant tables** (including `audit_logs` and `outbox_events`): dedicated schema `search_path`, restricted `app_runtime` (`NOBYPASSRLS`) role, and PostgreSQL `FORCE ROW LEVEL SECURITY`. Verify live at `GET /api/admin/isolation-proof`.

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
# Local strict CI gates (including AST File-Role Architecture Gate):
python scripts/check_architecture.py && ruff format --check . && ruff check . && mypy app scripts/check_architecture.py && pytest -v && docker build -t modular-saas-backend:local .
```
