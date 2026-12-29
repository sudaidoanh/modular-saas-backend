# Modular Enterprise SaaS Backend (`modular-saas-backend`)

[![Backend CI](https://img.shields.io/badge/CI-Ruff_%C2%B7_Mypy_%C2%B7_Pytest_%C2%B7_Docker-053758?style=flat-square)](./.github/workflows/ci.yml)
[![FastAPI](https://img.shields.io/badge/FastAPI-Python_3.13-009688?style=flat-square&logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com)
[![PostgreSQL](https://img.shields.io/badge/PostgreSQL_16-Schema%2BFORCE_RLS-336791?style=flat-square&logo=postgresql&logoColor=white)](https://www.postgresql.org)

Standalone **Modular Multi-Tenant Enterprise SaaS Backend** (**DDD + Clean Architecture**) supporting:
- **Platform Operator Control Plane:** Manage Companies, Subscription Plans (`Starter`, `Growth`, `Enterprise`), Module Entitlements, and **Automated 1% Monthly GMV Commission Billing** (netting refunds, issuing official monthly invoices due on the **1st of every month**).
- **Organization Core:** Self-managed **Branches (`chi nhánh`)** respecting plan limits, scoped RBAC (`platform_admin`, `company_owner`, `branch_manager`, `accountant`, `seller`, `customer_service`), and 3-layer PostgreSQL isolation (`company_<slug>` + `app_runtime NOBYPASSRLS` + `FORCE ROW LEVEL SECURITY`).
- **Interlocking Composable Modules:**
  - **Commerce** (branch-scoped catalog, orders, refunds → auto posts Accounting double-entry + 1% commission accrual)
  - **Accounting** (Chart of Accounts, strict balanced Double-Entry Journals `Debit == Credit`, Trial Balance)
  - **HRM** (branch-scoped employee directory & payroll base)
  - **Paid Lookup** (end-user pay-per-query verification service settled via Payment Engine + Accounting)
  - **Blog / CMS** (SEO articles embedded into the Company public portal)
  - **Async Jobs** (Dual-Cloud `local` / `aws_floci` / `azure_floci` CSV Import/Export + Worker + DLQ)

See [`docs/DOMAINS.md`](./docs/DOMAINS.md) for full domain classification and Kubernetes deployment topology (`Deployment/msb-api`, `Deployment/msb-worker`, `CronJob/msb-monthly-billing`).

## Quick Start & CI Verification

```bash
docker compose up -d --build
# Local strict CI gates:
ruff format --check . && ruff check . && mypy app && pytest -v && docker build -t modular-saas-backend:local .
```
