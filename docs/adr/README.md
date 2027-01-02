# Architecture Decision Records (ADRs)

Concise records explaining **why** key architectural choices were made in `modular-saas-backend`, what alternatives were rejected, and what trade-offs we explicitly accepted.

| ADR | Decision | Status |
| :--- | :--- | :---: |
| [ADR-001](./001-schema-per-tenant-and-force-rls.md) | **3-Layer Tenant Isolation:** Schema-per-tenant (`company_{slug}`) + `app_runtime NOBYPASSRLS` + 27-table `FORCE RLS` | Accepted |
| [ADR-002](./002-strict-modular-monolith-and-clean-architecture-ast-gate.md) | **Strict Modular Monolith + 100% Clean Architecture** enforced by zero-dependency Python AST CI gate (`ARCH001`–`ARCH905`) | Accepted |
| [ADR-003](./003-gateway-owned-request-id-tracing.md) | **Gateway-Owned Fail-Closed `X-Request-ID`** distributed tracing instead of trusting browser-supplied headers | Accepted |
| [ADR-004](./004-read-replica-and-post-commit-redis-cache.md) | **Primary/Replica Read-Write Split + Deferred Post-Commit Redis Cache Invalidation** | Accepted |
