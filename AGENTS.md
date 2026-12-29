# Agent Instructions — `modular-saas-backend`

This repository is the standalone **Modular Multi-Tenant Enterprise SaaS Backend**, structured into three explicit architectural tiers with **DDD Bounded Contexts** and **Clean Architecture** (`domain/`, `application/`, `infrastructure/`, `presentation/`):

1. **`app/platform/`** — Platform Operator Control Plane: Companies, Subscription Plans, Module Entitlements, Monthly 1% GMV Commission Billing (due 1st of month), Unified Payment Gateway & Webhook Idempotency.
2. **`app/organization/`** — Company Workspace Core: Self-managed **Branches (`chi nhánh`)**, Identity & RBAC (Platform Admin, Company Owner, Branch Manager, Accountant, Seller, Support), Workspace UI/SEO Config, 3-Layer Isolation Diagnostics, and Transactional Outbox.
3. **`app/modules/`** — Composable Business Applications gated by Company Subscription Entitlements:
   - `commerce/` (Branch-scoped Catalog, Orders, Refunds, automatic 1% Commission Accrual)
   - `accounting/` (Real Double-Entry Chart of Accounts & Balanced Journal Entries `Debit == Credit`)
   - `hrm/` (Branch-scoped Employee Directory & Payroll Base)
   - `lookup/` (Paid End-User Query / Verification Service with per-query payment)
   - `blog/` (Company CMS / Editorial Posts embeddable into Storefronts)
   - `async_jobs/` (Dual-Cloud Floci CSV Import/Export + Worker + DLQ)

## Mandatory Rules

- **Schema-per-Company + `branch_id` + `FORCE RLS`:** Every company owns `company_<slug>` accessed strictly via `app_runtime` (`NOSUPERUSER NOBYPASSRLS`) and fail-closed `company_session()`.
- **Entitlement Enforcement:** Every composable module endpoint MUST guard via `require_module_enabled(ModuleKey.<NAME>)`.
- **Financial Realism:** Double-entry accounting journals MUST balance (`sum(debit) == sum(credit)`). Platform 1% GMV commission MUST net refunds (`gross - refunds`) before issuing the 1st-of-month invoice.
- **Strict CI Gates (Run Before Every Commit):**
  ```bash
  ruff format --check . && ruff check . && mypy app && pytest -v
  ```
