# ADR-001: 3-Layer Tenant Isolation (Schema-per-Tenant + `NOBYPASSRLS` + 27-Table `FORCE RLS`)

**Status:** Accepted

## Context
A multi-tenant enterprise SaaS hosting Commerce, Inventory, Double-Entry Accounting, HRM, and Paid Lookup for competing companies cannot tolerate cross-tenant data leaks caused by a missing `WHERE company_id = :cid` clause in application code.

## Options Considered
1. **Shared tables with application-level `WHERE company_id` filters only:** Cheapest to operate, but a single forgotten filter leaks data across tenants.
2. **Database-per-tenant:** Strongest physical boundary, but connection pool fragmentation, Alembic migration fan-out, and RDS/CloudSQL instance costs explode beyond ~50–100 tenants.
3. **Hybrid 3-Layer Isolation (Chosen):** Dedicated PostgreSQL schema per company (`company_<slug>`) + restricted runtime role (`app_runtime` with `NOBYPASSRLS`) + PostgreSQL `FORCE ROW LEVEL SECURITY` on all 27 tenant tables, combined with SQLAlchemy 2.0 `schema_translate_map={"tenant": safe_schema}`.

## Decision
Every tenant request executes inside `company_session(ctx)` or `company_read_only_session(ctx)`, which fail-closed verifies `current_user == 'app_runtime'`, `search_path == '<safe_schema>, public'`, and `app.current_company_id == ctx.company_id` before running any query. Tenant DDL migrations and billing/retention sweeps run separately under `msb_owner` (`alembic` with 9 independent branches), while platform bootstrap uses `msb_admin`.

## Consequences
- **Positive:** Defense-in-depth — even an accidental wrong `company_id` or missing `WHERE` clause is rejected by PostgreSQL itself (provable live via `GET /api/admin/isolation-proof`). Clean tenant offboarding (`DROP SCHEMA` after retention countdown) and modular table creation only for subscribed modules.
- **Trade-offs:** Schema count scales cleanly into the low thousands on one PostgreSQL cluster; beyond ~2,000–5,000 tenants per cluster, horizontal sharding by company cohort (routing `company_id -> shard_dsn`) is required.
