# Visual Project Guide — Understand Modular Enterprise SaaS in 60 Seconds

> **Why this guide exists:** Modern SaaS repositories often bury the big picture under folders and acronyms. This page explains **what the platform does, how all moving parts connect, how tenant data stays safe, and how code is structured** using plain, human-friendly diagrams.

---

## 1. Mind Map — What Is This Project?

Start here for a 30-second mental model of the entire platform:

```mermaid
mindmap
  root((Modular Enterprise SaaS))
    Who Uses It
      Platform Operator
        Manages plans, companies & 1% billing
        Handles cross-realm support Kanban
      Company Admin & Staff
        Runs branches, staff & storefront
        Picks only the modules they need
      End Customers
        Shops on company storefront
        Logs in via Email OTP & tracks orders
      Temp Maintenance Tech
        Requests time-boxed read-only access
        Debugs issues without editing data
    What Businesses Can Do
      Sell Products (Commerce)
      Track Branch Stock (Inventory)
      Keep Balanced Books (Accounting)
      Manage Staff & Payroll (HRM)
      Sell Verified Queries (Paid Lookup)
      Publish SEO Articles (Blog CMS)
      Organize Work (Kanban & Chat)
      Run Bulk CSV Jobs (Async Jobs)
    How It Stays Safe & Fast
      3-Layer Tenant Isolation
        Own PostgreSQL schema per company
        FORCE Row-Level Security on 27 tables
        Restricted runtime DB role
      Production Scale
        Primary Write + Hot-Standby Read Replica
        Redis Cache, Rate Limit, Pub/Sub & Queue
        Gateway-owned X-Request-ID Tracing
    How Code Is Organized
      Strict Modular Monolith
        22 isolated modules
        Talk ONLY through public.py
      100% Strict Clean Architecture
        Pure Domain -> Ports -> App -> Infra
        Automated CI AST Gate (0 violations)
```

---

## 2. System Block Diagram — How Everything Connects

Think of the platform like a **modern shopping mall with shared utilities**: the mall operator provides power, security, billing, and hallways, while each company rents its own locked store space and turns on only the rooms it needs.

```mermaid
flowchart TB
    subgraph Users["1. People Using the Platform"]
        direction LR
        U1["End Customers\n(Storefront · OTP · Orders)"]
        U2["Company Teams\n(Owner · Manager · Seller · Accountant)"]
        U3["Platform Operators\n(Plans · Billing · Support Kanban)"]
    end

    subgraph Edge["2. Edge & Web Layer"]
        GW["Edge Gateway / Load Balancer\nInjects trusted X-Request-ID"]
        FE["Frontend App\nReact Router v7 SSR · Mantine UI\nEN/VI · Dynamic Tenant SEO"]
    end

    subgraph Core["3. Backend API — Strict Modular Monolith (FastAPI · Python 3.13)"]
        direction LR
        T1["Platform Control Plane\nPlans · Companies · 1% Billing\nPayments · Support Kanban"]
        T2["Organization Core\nBranches · RBAC · Workspace UI\nKanban · Chat · Audit · Outbox\nJIT Maintenance · Customer Portal"]
        T3["Composable Business Modules\nCommerce · Inventory · Accounting\nHRM · Paid Lookup · Blog · Async Jobs"]
        T1 <-->|"public.py gateways"| T2
        T2 <-->|"public.py gateways"| T3
        T1 <-->|"public.py gateways"| T3
    end

    subgraph Async["4. Background Workers & Real-Time"]
        direction LR
        W1["Dynamic Outbox Worker\nEmails & event relay"]
        W2["Async Jobs Worker\nBulk CSV import/export + DLQ"]
        W3["Monthly Billing & Retention Jobs\n1st-of-month 1% invoice + cleanup"]
        WS["WebSocket Hub\nLive alerts & chat"]
    end

    subgraph Data["5. Data, Cache & Cloud Infrastructure"]
        direction LR
        PGW[("PostgreSQL 16 Primary\nWrites + Migrations\npublic + company_* schemas")]
        PGR[("PostgreSQL 16 Replica\nRead-only queries\n0-lag streaming standby")]
        RED[("Redis 7\nTTL Cache · Lua Rate Limit\nWS Pub/Sub · Queue")]
        MAIL["SMTP / Mailpit\nOTP · Receipts · Alerts"]
        CLOUD["Object Storage & Queue\nLocal / AWS Floci / Azure Floci"]
    end

    U1 & U2 & U3 --> GW
    GW --> FE
    GW --> Core
    FE -->|"SSR & API calls"| Core

    Core -->|"Write TX"| PGW
    Core -->|"Read-only TX"| PGR
    PGW -.->|"WAL Replication"| PGR
    Core <--> RED
    Core <--> WS
    WS <-->|"Multi-node fan-out"| RED

    Core --> W1 & W2
    W1 & W3 --> PGW
    W1 & W3 --> MAIL
    W2 --> CLOUD
    W2 --> PGW
```

---

## 3. Real-World Business Flow — What Happens When a Customer Buys a Product?

Instead of isolated CRUD screens, modules **interlock automatically** just like a real business:

```mermaid
flowchart LR
    Step1["1. Customer Places Order\n(Commerce)"]
    Step2["2. Reserve Branch Stock\n(Inventory)\nAtomic check: never < 0"]
    Step3["3. Payment Webhook Arrives\n(Payments)\nVerify HMAC-SHA256 + Idempotency"]
    Step4["4. Auto Double-Entry Ledger\n(Accounting)\nDebit Cash = Credit Revenue"]
    Step5["5. Accrue 1% Platform Fee\n(Billing)\nRolled into 1st-of-month invoice"]
    Step6["6. Audit + Outbox + Alert\n(Audit & Realtime)\nEmail receipt + Live WS toast\nAll linked by 1 X-Request-ID"]

    Step1 --> Step2 --> Step3
    Step3 --> Step4
    Step3 --> Step5
    Step3 --> Step6
```

> **If a customer requests a refund:** the exact chain runs in reverse — stock is restored to the branch (`Inventory`), a reversing double-entry journal is posted (`Accounting`), and `-1%` commission credit is recorded (`Billing`).

---

## 4. How Tenant Data Stays Strictly Isolated (3 Security Locks)

Every company gets its own isolated vault inside PostgreSQL. Even if a bug tried to query another company's rows, **3 independent locks** block it fail-closed:

```mermaid
flowchart TD
    Req["Incoming Request\n(JWT + X-Company-Slug)"]
    Auth["Auth & Realm Check\nPlatform Admin ≠ Tenant User\n(Zero cross-realm access)"]

    subgraph DB["PostgreSQL 16 Database"]
        subgraph Pub["Schema: public (Platform Control Plane)"]
            PubTables["plans · companies · subscriptions\nbilling invoices · users · tickets"]
        end

        subgraph LockBox["3-Layer Tenant Vault (checked on EVERY transaction)"]
            L1["Lock 1: Dedicated Schema\nSET LOCAL search_path TO company_kuro_group"]
            L2["Lock 2: Restricted DB Role\napp_runtime (NOBYPASSRLS — cannot bypass RLS)"]
            L3["Lock 3: FORCE Row-Level Security\n27 tables enforce company_id = current_setting(...)"]
        end

        subgraph Tenants["Isolated Company Schemas"]
            direction LR
            T_A[("company_kuro_group\nKuro Retail Group\n27 FORCE-RLS tables")]
            T_B[("company_volt_labs\nVolt Hardware Labs\n27 FORCE-RLS tables")]
            T_N[("company_<new>\nAuto-migrated by msb_owner\nwhen tenant signs up")]
        end
    end

    Req --> Auth --> LockBox
    LockBox --> T_A
    LockBox -. "Blocked if token\nbelongs to Kuro" .x T_B
    Auth -->|"Platform realm only"| Pub
```

| DB Role | Purpose | Can Read Other Tenants? |
| :--- | :--- | :--- |
| `app_runtime` | All live HTTP API traffic | **No** (`NOBYPASSRLS` + `FORCE RLS` + schema lock) |
| `msb_owner` | Runs Alembic tenant migrations, retention cleanup & monthly billing worker | Scoped & audited background/DDL role only |
| `msb_admin` | Platform control-plane bootstrap & provisioning (`public` schema) | Never used for tenant runtime queries |

---

## 5. Inside Every Module — 100% Strict Clean Architecture

Every one of the **22 bounded contexts** follows the exact same clean layout so any developer can jump into any module and know immediately where everything lives:

```mermaid
flowchart LR
    subgraph Outside["Delivery & Wiring (Outer Ring)"]
        Router["presentation/\nrouter.py · schemas.py\nvalidators.py · dependencies.py\n(HTTP & validation only)"]
        Wiring["wiring.py (<= 80 lines)\nComposition Root\nConnects real adapters to services"]
        Public["public.py\nPublished Gateway\nONLY door for other modules"]
    end

    subgraph Core["Business Core (Inner Ring — 0 Frameworks)"]
        App["application/\nservice.py · use_cases.py\nOrchestrates use cases\nDepends ONLY on Ports"]
        Domain["domain/\nentities.py · rules.py · ports.py\nPure Python invariants\n& Protocol interfaces"]
    end

    subgraph Infra["Database & Adapters (Outer Ring)"]
        Repo["infrastructure/\nmodels.py (SQLAlchemy 2.0 ORM)\nrepository.py (implements Ports)"]
        DB[("PostgreSQL / Redis / Cloud")]
    end

    Router -->|"calls build_*_service()"| Wiring
    Router -->|"invokes use cases"| App
    Public -->|"lazy port lookup"| Wiring
    Wiring -->|"injects concrete repos"| App
    Wiring -->|"instantiates"| Repo
    App -->|"depends strictly on"| Domain
    Repo -.->|"implements Protocols in"| Domain
    Repo --> DB
```

### Why Humans Love This Structure
1. **Want to understand a business rule?** Open `domain/rules.py` or `domain/entities.py` — pure Python, no FastAPI, no SQLAlchemy, readable like plain English.
2. **Want to see what a feature does end-to-end?** Open `application/service.py` — no SQL noise, no HTTP boilerplate.
3. **Want to trace an API endpoint?** Open `presentation/router.py` (capped at `<= 260` lines) + `schemas.py` + `validators.py`.
4. **Want to see how Module A talks to Module B?** Look ONLY at `public.py` — cross-module internal imports are impossible (`ARCH901` fails CI automatically).
5. **Want to extract a module into a microservice later?** Replace the body of its `public.py` with HTTP/gRPC calls — zero callers need to change.

---

## 6. Quick Reference Map — Where to Look Next

| I want to learn about... | Go to |
| :--- | :--- |
| Full bounded-context matrix, K8s workloads & AST CI rules (`ARCH001`–`ARCH905`) | [`docs/DOMAINS.md`](./DOMAINS.md) |
| OWASP Top 10 security controls & verification checklist | [`docs/SECURITY_OWASP_AUDIT.md`](./SECURITY_OWASP_AUDIT.md) |
| Running locally with Docker Compose, Alembic migrations & CI commands | [`README.md`](../README.md) |
| Automated AST architecture rules source code | [`scripts/check_architecture.py`](../scripts/check_architecture.py) |
