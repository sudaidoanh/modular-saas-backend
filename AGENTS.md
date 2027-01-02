# Agent Instructions — `modular-saas-backend`

This repository is the standalone **Modular Multi-Tenant Enterprise SaaS Backend**, structured into three explicit architectural tiers with **100% Strict Clean Architecture (100% DIP)**, **Strict Modular Monolith Isolation**, **DDD Bounded Contexts** (`domain/`, `application/`, `infrastructure/`, `presentation/`, `wiring.py`, `public.py`), and **100% SQLAlchemy 2.0 ORM**:

1. **`app/platform/`** — Platform Operator Control Plane: Companies, Subscription Plans, Module Entitlements, Monthly 1% GMV Commission Billing (due 1st of month), Unified Payment Gateway & Webhook Idempotency, and Platform Support/Messaging.
2. **`app/organization/`** — Company Workspace Core: Self-managed **Branches (`chi nhánh`)**, Identity & RBAC (Platform Admin, Company Owner, Branch Manager, Accountant, Seller, Customer Service), Workspace UI/SEO Config, Tenant Kanban, Internal Messaging, JIT Maintenance Access, Customer Portal (OTP + Order Tracking), 3-Layer Isolation Diagnostics, and System-Wide Audit Logs & Transactional Outbox.
3. **`app/modules/`** — Composable Business Applications gated by Company Subscription Entitlements:
   - `commerce/` (Branch-scoped Catalog, Orders, Refunds, automatic 1% Commission Accrual)
   - `inventory/` (Per-branch Stock Balances, Adjustments, Inter-Branch Transfers, Ledger)
   - `accounting/` (Real Double-Entry Chart of Accounts & Balanced Journal Entries `Debit == Credit`)
   - `hrm/` (Branch-scoped Employee Directory & Payroll Runs)
   - `lookup/` (Paid End-User Query / Verification Service with per-query payment)
   - `blog/` (Company CMS / Editorial Posts embeddable into Storefronts)
   - `async_jobs/` (Dual-Cloud Floci CSV Import/Export + Worker + DLQ)

## 100% Strict Clean Architecture, Strict Modular Monolith & SQLAlchemy 2.0 ORM

Every Python module under `app/` MUST follow the strict file-role separation, Dependency Inversion Principle (DIP), module isolation boundaries, and ORM rules enforced mechanically by **`scripts/check_architecture.py`** and documented in **`.gemini/rules/backend-ddd.md`**:
- **Public Gateways (`<tier>/<ctx>/public.py`, `ARCH901` & strict `ARCH905`):** The **only** allowed cross-module entrypoint. Must return pure Python DTOs/dataclasses/dicts/primitives (zero `sqlalchemy`, `shared_kernel.infrastructure.db.*`, ORM models, FastAPI, Pydantic, or raw SQL), accept optional opaque `conn: TransactionHandle | None = None` for cross-module atomic transactions (narrowed fail-closed via `narrow_connection(conn)` inside repositories), resolve adapters lazily via `wiring.py`, and expose batch lookup helpers to avoid N+1 queries.
- **Per-Module Composition Root (`wiring.py`, `module_wiring`, `<= 80L`, `ARCH802`):** Tiny factory-only Composition Root (`app/shared_kernel/wiring.py`, `app/platform/wiring.py`, and `app/{modules,organization,platform}/<ctx>/wiring.py`) with explicit `__all__` and explicit `is not None` dependency injection that assembles concrete `infrastructure/` adapters into `application/` services for routers, CLIs, and `public.py`. Strictly forbids classes, FastAPI, Pydantic/`pydantic_settings`, `@router.*`, `sqlalchemy`, DB session/engine/package imports, and raw SQL.
- **SQLAlchemy 2.0 ORM Models (`infrastructure/models.py`, `ARCH904`):** Single-owner declarative models using `ControlBase` (`schema="public"`) or `TenantBase` (`schema="tenant"` translated dynamically via `schema_translate_map={"tenant": safe_schema}`). Never import another module's `models.py` and never call `create_all()` (Alembic exclusively owns schema DDL).
- **Zero Raw SQL (`ARCH904`):** All business repositories (`infrastructure/{repository,*_repository}.py`), ORM model files, `shared_kernel` repositories, and `app/bootstrap/seed.py` are strictly forbidden from calling `sqlalchemy.text(...)` or `exec_driver_sql(...)` (sole allowlist: `app/organization/isolation/infrastructure/repository.py` for PostgreSQL `pg_class`/`SAVEPOINT` RLS proof).
- **Zero Reverse Dependencies (`ARCH902` & `ARCH903`):** `app/shared_kernel/**` must never import `app.{modules,organization,platform,bootstrap}.*` (use `gateway_registry.py` ports wired in `app/bootstrap/app_factory.py`); no runtime module may import `app.bootstrap.*`.
- **Routers (`presentation/router.py`, `*_router.py`, `<= 260L`):** Thin HTTP dispatch only — construct services via `wiring.py`; no `BaseModel`/`create_model()`/schema subclasses, no Pydantic validators, no SQLAlchemy/DB sessions, and no repository/DB/wildcard `infrastructure` imports.
- **Schemas (`presentation/schemas.py`, `*_schemas.py`, `<= 260L`):** Pure Pydantic DTOs/validators — no FastAPI, SQLAlchemy, or repository/DB `infrastructure` imports.
- **Validators (`presentation/validators.py`, `*_validators.py`, `<= 180L`):** Request/upload validation helpers — no `APIRouter`/`FastAPI`, `BaseModel`, or DB/repository access.
- **Application (`application/{service,*_service,use_cases,*_cli}.py`, `ARCH501`–`ARCH504`):** Pure port-driven orchestration depending ONLY on `domain/ports.py` `Protocol`s and `domain/{entities,rules}.py` — zero FastAPI/`@router.*`, `pydantic`/`BaseModel`, SQLAlchemy/DB session calls, or `*.infrastructure*` / `*.wiring*` imports (exact 4-file `APPLICATION_CLI_WIRING_ALLOWLIST` permits `build_*` from own `wiring.py` only: `outbox_worker_cli.py`, `monthly_close_cli.py`, `anniversary_billing_cli.py`, `retention_worker_cli.py`).
- **Infrastructure (`infrastructure/{repository,*_repository}.py`):** Persistence adapters implementing `domain/ports.py` and narrowing `TransactionHandle` via `narrow_connection(conn)` — no FastAPI or `pydantic`/`BaseModel`; `admin_transaction()` and `owner_transaction()` strictly restricted to their allowlists.
- **Domain (`domain/{constants,entities,value_objects,exceptions,ports,rules,gateway_registry}.py`):** Pure Python entities, business invariants (`rules.py`), and `Protocol` ports (`ports.py`) — zero framework or outer-layer imports (`ARCH701`–`ARCH702`).
- **Zero Unclassified Files:** Never place stray helper/utility files under `app/` (`ARCH001`).

## Mandatory Rules

- **Schema-per-Company + `branch_id` + `FORCE RLS`:** Every company owns `company_<slug>` accessed strictly via `app_runtime` (`NOSUPERUSER NOBYPASSRLS`) and fail-closed `company_session()`.
- **Entitlement Enforcement:** Every composable module endpoint MUST guard via `require_module_enabled(ModuleKey.<NAME>)`.
- **Financial Realism:** Double-entry accounting journals MUST balance (`sum(debit) == sum(credit)`). Platform 1% GMV commission MUST net refunds (`gross - refunds`) before issuing the 1st-of-month invoice.
- **Strict CI Gates (Run Before Every Commit):**
  ```bash
  python scripts/check_architecture.py && ruff format --check . && ruff check . && mypy app scripts/check_architecture.py && pytest -v
  ```
