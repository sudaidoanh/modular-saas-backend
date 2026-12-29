# Backend DDD & Clean Architecture Rules

- **Layer Dependency Rule:** `presentation` -> `application` -> `domain` <- `infrastructure`. Never invert this dependency direction.
- **No Cross-Domain Table Coupling:** A bounded context repository may only query tables belonging to its own domain inside the active `tenant_<slug>` schema (or read-only projections via explicit application service interfaces).
- **No Hardcoded Magic Strings:** Centralize role names, permissions, order statuses, queue lanes, and storage bucket kinds in `app/shared_kernel/domain/constants.py` or the owning domain's `domain/constants.py`.
- **Fail-Closed DB Access:** `admin_transaction()` is strictly reserved for control-plane bootstrap and tenant schema DDL provisioning. Never use `admin_transaction()` for runtime tenant reads/writes.
- **Formatting & Typing Gate:** Every function must have full Python type annotations (`mypy app` strict) and conform to `ruff format` (line length 100, LF line endings).
- **Container & K8s Readiness:** Keep `/api/health/live` (liveness) and `/api/health/ready` (DB readiness) fast, non-blocking, and free of tenant headers.
