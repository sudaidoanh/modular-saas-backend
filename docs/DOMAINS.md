# Domain Classification & Deployment Architecture (`modular-saas-backend`)

## 1. Strategic Architecture — 3-Tier Modular Enterprise Platform

```mermaid
flowchart TD
    subgraph Platform["Tier 1 — Platform Control Plane (public schema)"]
        Plans["Plans & Module Packages\nStarter · Growth · Enterprise"]
        Companies["Company Registry & Provisioner"]
        Billing["Monthly 1% GMV Commission Engine\nAuto-aggregated for 1st of Month"]
        PayEngine["Unified HMAC Payment Engine\n4 Flows: Sub · Order/Refund · Lookup · 1% Fee"]
    end

    subgraph Org["Tier 2 — Company Workspace Core (company_{slug} + FORCE RLS)"]
        Branches["Branches (Chi nhanh)\nSelf-managed operational units"]
        RBAC["Identity & Scoped RBAC\nPlatform · Company · Branch"]
        UI["Workspace UI, Menu & SSR SEO"]
        Portal["Customer Portal\nOTP Auth & Order Tracking"]
        Audit["Audit Logs & Transactional Outbox"]
    end

    subgraph Modules["Tier 3 — Composable Business Modules (Subscription-Gated)"]
        Commerce["Commerce\nCatalog · Branch Orders · Refunds"]
        Inventory["Inventory\nPer-Branch Stock · Transfers · Ledger"]
        Accounting["Accounting\nChart of Accounts · Balanced Journals (Dr=Cr)"]
        HRM["HRM\nBranch Staff Directory"]
        Lookup["Paid Lookup\nPay-per-query Verified Records"]
        Blog["Blog / CMS\nSEO Articles Embedded in Storefront"]
        Jobs["Async Jobs\nDual-Cloud Floci Storage + Queue + DLQ"]
    end

    Commerce -- "Order Paid / Refunded (+1% / -1%)" --> Billing
    Commerce -- "Auto Double-Entry Journal" --> Accounting
    Inventory -- "Syncs Product Stock" --> Commerce
    Billing -- "Owner Pays 1st-of-Month Invoice" --> Accounting
    Lookup -- "Paid Query Fee" --> Accounting
    HRM -- "Assigns Staff" --> Branches
    Blog -- "Embeds Articles" --> UI
    Portal -- "Tracks Orders" --> Commerce
```

---

## 2. Bounded Context Classification Matrix

| Tier | Context / Module | DDD Type | Storage Boundary | Runtime Workload | Real-World Business Invariants |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Platform** | `app/platform/plans` | Core | `public.{plans,company_subscriptions}` | API | Plan limits (`max_branches`, `included_modules`) enforced on provisioning & module access |
| **Platform** | `app/platform/companies` | Core | `public.companies` + `company_<slug>` DDL | API + Migration Job | Sole allowlisted `admin_transaction()` provisioning boundary for tenant schema creation |
| **Platform** | `app/platform/billing` | Core | `public.{commission_accruals,monthly_commission_invoices}` | API + 1st-of-Month CronJob | 1% (`100 bps`) accrual on settled sales, negative reversal on refunds, itemized monthly invoice due 1st of month |
| **Platform** | `app/platform/payments` | Supporting | `public.payment_webhook_events` + `company_<slug>.payment_ledger` | API | Unified HMAC-SHA256 webhook verification + idempotency across all 4 payment flows |
| **Organization** | `app/organization/identity` | Generic | `public.{users,company_memberships}` | API | Scoped RBAC (`platform_admin`, `company_owner`, `branch_manager`, `accountant`, `seller`, `customer_service`) |
| **Organization** | `app/organization/branches` | Core | `company_<slug>.branches` | API | Plan `max_branches` enforcement, self-managed branch code/address/status |
| **Organization** | `app/organization/workspace` | Core | `company_<slug>.workspace_ui_configs` | API | Dynamic SSR SEO, custom header menu, homepage blocks, module-aware sidebar |
| **Organization** | `app/organization/customer_portal` | Supporting | `public.customer_otp_codes` + `company_<slug>.{orders,order_items}` | API | Email OTP challenge/verify flow (10-min TTL, one-time consumption) + scoped customer order tracking |
| **Organization** | `app/organization/audit` | Supporting | `company_<slug>.{audit_logs,outbox_events}` | API + Outbox Worker | Atomic audit trail + transactional outbox relay (`FOR UPDATE SKIP LOCKED`) with retry & DLQ |
| **Organization** | `app/organization/isolation` | Supporting | Introspection on `company_<slug>` | API | Live 3-layer proof (`company_<slug>` + `app_runtime NOBYPASSRLS` + `FORCE RLS` spoof test) |
| **Module** | `app/modules/commerce` | Core | `company_<slug>.{categories,products,orders,order_items,order_refunds}` | API | Branch-scoped orders, atomic stock decrement, partial/full refunds, triggers Accounting journal + 1% Commission accrual |
| **Module** | `app/modules/inventory` | Core | `company_<slug>.{branch_inventory,stock_transfers}` | API | Per-branch stock balances, non-negative enforcement, atomic inter-branch transfers, product stock sync |
| **Module** | `app/modules/accounting` | Core | `company_<slug>.{chart_of_accounts,journal_entries,journal_lines,accounting_period_locks}` | API | Strict Double-Entry bookkeeping (`SUM(debit) == SUM(credit)`), Period Locks & Trial Balance / P&L / Balance Sheet |
| **Module** | `app/modules/hrm` | Supporting | `company_<slug>.{employees,payroll_runs}` | API | Branch-assigned employees, department, title, base compensation & monthly payroll runs |
| **Module** | `app/modules/lookup` | Core | `company_<slug>.{lookup_records,lookup_orders}` | API | Pay-per-query verification service settled via Payment Engine + Accounting revenue posting |
| **Module** | `app/modules/blog` | Supporting | `company_<slug>.blog_posts` | API | Published articles with slug/SEO rendered inside Company public portal |
| **Module** | `app/modules/async_jobs` | Supporting | `company_<slug>.async_jobs` + Cloud Ports | API + Worker Pod | Dual-Cloud `local` / `aws_floci` / `azure_floci` CSV Import/Export + DLQ |

---

## 3. Kubernetes Deployment Model (Single OCI Image)

| Workload | Command | Purpose |
| :--- | :--- | :--- |
| `Deployment/msb-api` | `uvicorn app.main:app --host 0.0.0.0 --port 8000` | HTTP API (`/api/health/live`, `/api/health/ready`) |
| `Deployment/msb-worker` | `python -m app.modules.async_jobs.application.worker_cli` | Queue consumer (`relay-fast`, `pdf-batch`, DLQ) |
| `Deployment/msb-outbox-worker` | `python -m app.organization.audit.application.outbox_worker_cli` | Transactional outbox relay with `FOR UPDATE SKIP LOCKED` |
| `Job/msb-migration` | `python -m app.shared_kernel.infrastructure.db.migration_cli` | Versioned DDL migrations across `public` + all `company_<slug>` schemas |
| `CronJob/msb-monthly-billing` (`0 0 1 * *`) | `python -m app.platform.billing.application.monthly_close_cli` | Generates 1% GMV Commission Invoices on the 1st of every month |

---

## 4. File-Role 100% Strict Clean Architecture Matrix & Automated AST Gate (`scripts/check_architecture.py`)

Every non-`__init__.py` Python file under `app/` is statically verified on every CI run (`.github/workflows/ci.yml` → `Architecture & File-Role Gate`) and in `tests/ops/test_architecture_rules.py` + `tests/ops/test_clean_architecture_foundation.py` using Python's `ast` module. Any unclassified file under `app/` fails immediately with `ARCH001`.

| Role | Allowed Path / Filename Pattern | Max Lines (`ARCH002`) | Enforced Boundary Rules |
| :--- | :--- | :---: | :--- |
| **`entrypoint`** | `app/main.py` | — | `ARCH801` no `@router.*`, `BaseModel` subclasses, direct `*_repository` imports, or `sqlalchemy`/DB session calls |
| **`bootstrap`** | `app/bootstrap/app_factory.py`, `app/bootstrap/seed.py` | — | `ARCH801` no `@router.*`, `BaseModel` subclasses, or direct `*_repository` imports; no `sqlalchemy`/DB session calls in `app_factory.py`; `ARCH904` no `text()`/`exec_driver_sql()` in `seed.py` (100% SQLAlchemy 2.0 ORM + `public.py` gateways) |
| **`module_wiring`** | `app/shared_kernel/wiring.py`, `app/platform/wiring.py`, `app/{modules,organization,platform}/<ctx>/wiring.py` | `80` | `ARCH802` Composition Root factory functions only: no class definitions, `fastapi`, `pydantic`/`pydantic_settings`/`BaseModel`, `@router.*`, `sqlalchemy`, DB session/engine/package/wildcard imports, or DB/raw-SQL calls; respects `ARCH901`–`ARCH903` |
| **`module_public_gateway`** | `app/{modules,organization,platform}/<ctx>/public.py` | — | Strict `ARCH905` no FastAPI, Pydantic/`BaseModel`, `@router.*`, `sqlalchemy`, `shared_kernel.infrastructure.db.*`, DB session calls/`exec_driver_sql()`, ORM `models.py` imports, or `ControlBase`/`TenantBase` ORM classes (`TransactionHandle` only); `ARCH901` no cross-module internals; `ARCH903` no `app.bootstrap.*` |
| **`presentation_router`** | `**/presentation/router.py`, `*_router.py` | `260` | `ARCH101` no `BaseModel`/`create_model()`/schema subclasses; `ARCH102` no `@field_validator`/`@model_validator`; `ARCH103` no `sqlalchemy`/DB session calls; `ARCH104` no `*Repository` classes; `ARCH105` no repository, package-level `infrastructure`, wildcard `*.infrastructure*`, or `shared_kernel.infrastructure.db*` imports; `ARCH901` no cross-module internals |
| **`presentation_schemas`** | `**/presentation/schemas.py`, `*_schemas.py` | `260` | `ARCH201` no `fastapi` imports; `ARCH202` no `@router.*` decorators; `ARCH203` no `sqlalchemy`/DB sessions, `*Repository` classes, or repository/DB/wildcard `infrastructure` imports; `ARCH901` no cross-module internals |
| **`presentation_validators`** | `**/presentation/validators.py`, `*_validators.py` | `180` | `ARCH301` no `APIRouter`/`FastAPI`/`@router.*`; `ARCH302` no `BaseModel`; `ARCH303` no `sqlalchemy`/DB sessions, `*Repository` classes, or repository/DB/wildcard `infrastructure` imports; `ARCH901` no cross-module internals |
| **`presentation_dependencies`** | `**/presentation/dependencies.py`, `app/shared_kernel/presentation/idempotency.py` | `220` | `ARCH401` no `sqlalchemy`/DB session calls or `BaseModel` subclasses |
| **`presentation_exception_handlers`** | `app/shared_kernel/presentation/exception_handlers.py` | `120` | `ARCH402` no `sqlalchemy`/DB session calls or `BaseModel` subclasses |
| **`application`** | `**/application/{service,*_service,use_cases,*_cli}.py` | — | `ARCH501` no `fastapi` imports or `@router.*` decorators; `ARCH502` no `pydantic` imports or `BaseModel` subclasses; `ARCH503` no `sqlalchemy`/DB session calls; `ARCH504` zero `*.infrastructure*` or `*.wiring*` imports repo-wide (exact 4-file `APPLICATION_CLI_WIRING_ALLOWLIST` permits own `build_*` only); `ARCH901` no cross-module internals; `ARCH903` no `app.bootstrap.*` |
| **`infrastructure_repository`** | `**/infrastructure/{repository,*_repository}.py` | — | `ARCH601` no `fastapi` imports; `ARCH602` no `pydantic` imports or `BaseModel` subclasses; `ARCH603` no `@router.*` decorators; `ARCH604` no `admin_transaction()`/`owner_transaction()` outside allowlists; `ARCH901` no cross-module internals; `ARCH904` zero `text()`/`exec_driver_sql()` outside `app/organization/isolation/infrastructure/repository.py`; narrows `TransactionHandle` via `narrow_connection(conn)` fail-closed |
| **`infrastructure_models`** | `**/infrastructure/{models,*_models}.py`, `app/shared_kernel/infrastructure/db/{models,*_models}.py` | — | `ARCH601`–`ARCH603` no FastAPI/Pydantic/`@router.*`; `ARCH604` no DB session calls; `ARCH904` no `text()`/`exec_driver_sql()`; `ARCH901` single-owner module isolation (`ControlBase` for `public.*`, `TenantBase` + `schema_translate_map` for `company_<slug>.*`) |
| **`shared_infrastructure`** | `app/shared_kernel/infrastructure/config.py`, `app/shared_kernel/infrastructure/{cache,cloud,db,mail,observability,payment,realtime,security}/*.py` | — | `ARCH605` no `fastapi` imports, `BaseModel` subclasses (`BaseSettings` permitted in `config.py`), or `@router.*` decorators; `ARCH604` no `admin_transaction()`/`owner_transaction()` outside `app/shared_kernel/infrastructure/db/*`; `ARCH902`/`ARCH903` zero reverse dependencies on modules/org/platform/bootstrap |
| **`domain`** | `**/domain/{constants,entities,value_objects,exceptions,ports,rules,gateway_registry}.py` | — | `ARCH701` no `fastapi`/`sqlalchemy`/`pydantic`/`pydantic_settings` imports; `ARCH702` no outer-layer `app.*.{application,infrastructure,presentation}` imports; `ARCH901` no cross-module internals |

### Strict Clean Architecture & Modular Monolith Rules (`ARCH504`, `ARCH802`, `ARCH901`–`ARCH905`)

- **`ARCH504` (100% Dependency Inversion in `application/`):** Every application service and use case across `modules`, `organization`, and `platform` depends solely on `Protocol` ports (`domain/ports.py`), pure domain rules/entities (`domain/{entities,rules}.py`), and cross-module `public.py` gateways — zero `*.infrastructure*` or `*.wiring*` imports (exact 4-file `APPLICATION_CLI_WIRING_ALLOWLIST` permits `build_*` from own `wiring.py` only).
- **`ARCH802` (Per-Module Composition Root `wiring.py`):** Thin factory-only wiring modules (`<= 80` lines) assemble concrete `infrastructure/` adapters into `application/` services for routers, CLIs, and `public.py` — zero classes, frameworks, `sqlalchemy`, or DB session/engine/package/wildcard imports.
- **`ARCH901` (Strict Module Isolation):** Every bounded context may import ONLY itself, `app.shared_kernel.*`, or another context's exact `public.py` gateway (`app.<group>.<other>.public`). Absolute, relative (`from ...other.*`), and package-level cross-module leaks fail CI.
- **`ARCH902` (Zero `shared_kernel` Reverse Dependencies):** `app/shared_kernel/**` may never import `app.{modules,organization,platform,bootstrap}.*`; runtime ports live in `app/shared_kernel/domain/gateway_registry.py` and are wired in `app/bootstrap/app_factory.py`.
- **`ARCH903` (Zero Runtime -> Bootstrap Leaks):** No runtime module (`modules`, `organization`, `platform`, `shared_kernel`) may import `app.bootstrap.*`.
- **`ARCH904` (100% SQLAlchemy 2.0 ORM):** Business repositories, ORM models, `shared_kernel` repositories, and `app/bootstrap/seed.py` may never call `sqlalchemy.text(...)` or `exec_driver_sql(...)` (sole allowlist: `app/organization/isolation/infrastructure/repository.py`).
- **`ARCH905` (Strict Public Gateway Contract & `TransactionHandle`):** `public.py` gateways must return pure DTOs/dicts/primitives, accept optional opaque `conn: TransactionHandle | None = None` (narrowed fail-closed via `narrow_connection(conn)` in repositories), resolve adapters lazily via `wiring.py`, and never import FastAPI, Pydantic, `sqlalchemy`, `shared_kernel.infrastructure.db.*`, raw SQL, ORM `models.py`, or `ControlBase`/`TenantBase`.

### Running the Architecture Gate Locally

```bash
# Scan the entire app/ tree (fails non-zero on any violation):
python scripts/check_architecture.py

# Scan a specific bounded context (fails exit code 2 if scope path does not exist):
python scripts/check_architecture.py --scope app/modules/commerce
```
