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

    subgraph Org["Tier 2 — Company Workspace Core (company_<slug> + FORCE RLS)"]
        Branches["Branches (Chi nhanh)\nSelf-managed operational units"]
        RBAC["Identity & Scoped RBAC\nPlatform · Company · Branch"]
        UI["Workspace UI, Menu & SSR SEO"]
        Outbox["Domain Events / Outbox"]
    end

    subgraph Modules["Tier 3 — Composable Business Modules (Subscription-Gated)"]
        Commerce["Commerce\nCatalog · Branch Orders · Refunds"]
        Accounting["Accounting\nChart of Accounts · Balanced Journals (Dr=Cr)"]
        HRM["HRM\nBranch Staff Directory"]
        Lookup["Paid Lookup\nPay-per-query Verified Records"]
        Blog["Blog / CMS\nSEO Articles Embedded in Storefront"]
        Jobs["Async Jobs\nDual-Cloud Floci Storage + Queue + DLQ"]
    end

    Commerce -- "Order Paid / Refunded (+1% / -1%)" --> Billing
    Commerce -- "Auto Double-Entry Journal" --> Accounting
    Billing -- "Owner Pays 1st-of-Month Invoice" --> Accounting
    Lookup -- "Paid Query Fee" --> Accounting
    HRM -- "Assigns Staff" --> Branches
    Blog -- "Embeds Articles" --> UI
```

---

## 2. Bounded Context Classification Matrix

| Tier | Context / Module | DDD Type | Storage Boundary | Runtime Workload | Real-World Business Invariants |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Platform** | `app/platform/plans` | Core | `public.{plans,company_subscriptions}` | API | Plan limits (`max_branches`, `included_modules`) enforced on provisioning & module access |
| **Platform** | `app/platform/billing` | Core | `public.{commission_accruals,monthly_commission_invoices}` | API + 1st-of-Month CronJob | 1% (`100 bps`) accrual on settled sales, negative reversal on refunds, itemized monthly invoice due 1st of month |
| **Platform** | `app/platform/payments` | Supporting | `public.payment_webhook_events` + `company_<slug>.payment_ledger` | API | Unified HMAC-SHA256 webhook verification + idempotency across all 4 payment flows |
| **Organization** | `app/organization/identity` | Generic | `public.{users,company_memberships}` | API | Scoped RBAC (`platform_admin`, `company_owner`, `branch_manager`, `accountant`, `seller`, `customer_service`) |
| **Organization** | `app/organization/branches` | Core | `company_<slug>.branches` | API | Plan `max_branches` enforcement, self-managed branch code/address/status |
| **Organization** | `app/organization/workspace` | Core | `company_<slug>.workspace_ui_configs` | API | Dynamic SSR SEO, custom header menu, homepage blocks, module-aware sidebar |
| **Organization** | `app/organization/isolation` | Supporting | Introspection on `company_<slug>` | API | Live 3-layer proof (`company_<slug>` + `app_runtime NOBYPASSRLS` + `FORCE RLS` spoof test) |
| **Module** | `app/modules/commerce` | Core | `company_<slug>.{categories,products,orders,order_items}` | API | Branch-scoped orders, atomic stock decrement, triggers Accounting journal + 1% Commission accrual |
| **Module** | `app/modules/accounting` | Core | `company_<slug>.{chart_of_accounts,journal_entries,journal_lines}` | API | Strict Double-Entry bookkeeping (`SUM(debit) == SUM(credit)`) + Trial Balance |
| **Module** | `app/modules/hrm` | Supporting | `company_<slug>.employees` | API | Branch-assigned employees, department, title, base compensation |
| **Module** | `app/modules/lookup` | Core | `company_<slug>.{lookup_records,lookup_orders}` | API | Pay-per-query verification service settled via Payment Engine + Accounting revenue posting |
| **Module** | `app/modules/blog` | Supporting | `company_<slug>.blog_posts` | API | Published articles with slug/SEO rendered inside Company public portal |
| **Module** | `app/modules/async_jobs` | Supporting | `company_<slug>.async_jobs` + Cloud Ports | API + Worker Pod | Dual-Cloud `local` / `aws_floci` / `azure_floci` CSV Import/Export + DLQ |

---

## 3. Kubernetes Deployment Model (Single OCI Image)

| Workload | Command | Purpose |
| :--- | :--- | :--- |
| `Deployment/msb-api` | `uvicorn app.main:app --host 0.0.0.0 --port 8000` | HTTP API (`/api/health/live`, `/api/health/ready`) |
| `Deployment/msb-worker` | `python -m app.modules.async_jobs.application.worker_cli` | Queue consumer (`relay-fast`, `pdf-batch`, DLQ) |
| `CronJob/msb-monthly-billing` (`0 0 1 * *`) | `python -m app.platform.billing.application.monthly_close_cli` | Generates 1% GMV Commission Invoices on the 1st of every month |
