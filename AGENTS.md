# Agent Instructions — `modular-saas-backend`

This repository is the standalone **Modular Multi-Tenant Enterprise SaaS Backend**, structured into three explicit architectural tiers with **DDD Bounded Contexts** and **Clean Architecture** (`domain/`, `application/`, `infrastructure/`, `presentation/`):

1. **`app/platform/`** — Platform Operator Control Plane: Companies, Subscription Plans, Module Entitlements, Monthly 1% GMV Commission Billing (due 1st of month), Unified Payment Gateway & Webhook Idempotency.
2. **`app/organization/`** — Company Workspace Core: Self-managed **Branches (`chi nhánh`)**, Identity & RBAC (Platform Admin, Company Owner, Branch Manager, Accountant, Seller, Support), Workspace UI/SEO Config, Customer Portal (OTP + Order Tracking), 3-Layer Isolation Diagnostics, and System-Wide Audit Logs & Transactional Outbox.
3. **`app/modules/`** — Composable Business Applications gated by Company Subscription Entitlements:
   - `commerce/` (Branch-scoped Catalog, Orders, Refunds, automatic 1% Commission Accrual)
   - `inventory/` (Per-branch Stock Balances, Adjustments, Inter-Branch Transfers, Ledger)
   - `accounting/` (Real Double-Entry Chart of Accounts & Balanced Journal Entries `Debit == Credit`)
   - `hrm/` (Branch-scoped Employee Directory & Payroll Base)
   - `lookup/` (Paid End-User Query / Verification Service with per-query payment)
   - `blog/` (Company CMS / Editorial Posts embeddable into Storefronts)
   - `async_jobs/` (Dual-Cloud Floci CSV Import/Export + Worker + DLQ)

## Strict File-Role Architecture

Every Python module under `app/` MUST follow the strict file-role separation and line budgets enforced by **`scripts/check_architecture.py`** and documented in **`.gemini/rules/backend-ddd.md`**:
- **Routers (`presentation/router.py`, `*_router.py`, `<= 260L`):** Thin HTTP dispatch only — no `BaseModel`/`create_model()`/schema subclasses, no Pydantic validators, no SQLAlchemy/DB sessions, and no repository/DB/wildcard `infrastructure` imports.
- **Schemas (`presentation/schemas.py`, `*_schemas.py`, `<= 260L`):** Pure Pydantic DTOs/validators — no FastAPI, SQLAlchemy, or repository/DB `infrastructure` imports.
- **Validators (`presentation/validators.py`, `*_validators.py`, `<= 180L`):** Request/upload validation helpers — no `APIRouter`/`FastAPI`, `BaseModel`, or DB/repository access.
- **Application (`application/{service,*_service,use_cases,*_cli}.py`):** Orchestration only — no FastAPI/`@router.*`, `pydantic`/`BaseModel`, or raw SQL/DB session calls.
- **Infrastructure (`infrastructure/{repository,*_repository}.py`):** Persistence only — no FastAPI or `pydantic`/`BaseModel`; `admin_transaction()` strictly restricted to the allowlist (`app/shared_kernel/infrastructure/db/*`, `app/platform/companies/infrastructure/repository.py`, `app/bootstrap/seed.py`).
- **Domain (`domain/{constants,entities,value_objects,exceptions,ports,rules}.py`):** Pure Python — zero framework or outer-layer imports.
- **Zero Unclassified Files:** Never place stray helper/utility files under `app/` (`ARCH001`).

## Mandatory Rules

- **Schema-per-Company + `branch_id` + `FORCE RLS`:** Every company owns `company_<slug>` accessed strictly via `app_runtime` (`NOSUPERUSER NOBYPASSRLS`) and fail-closed `company_session()`.
- **Entitlement Enforcement:** Every composable module endpoint MUST guard via `require_module_enabled(ModuleKey.<NAME>)`.
- **Financial Realism:** Double-entry accounting journals MUST balance (`sum(debit) == sum(credit)`). Platform 1% GMV commission MUST net refunds (`gross - refunds`) before issuing the 1st-of-month invoice.
- **Strict CI Gates (Run Before Every Commit):**
  ```bash
  python scripts/check_architecture.py && ruff format --check . && ruff check . && mypy app scripts/check_architecture.py && pytest -v
  ```
