# Backend DDD, 100% Strict Clean Architecture, Strict Modular Monolith & SQLAlchemy 2.0 ORM Rules

- **Strict Dependency Rule (100% DIP — `ARCH504` & `ARCH802`):** `presentation` -> `application` -> `domain` <- `infrastructure`. Never invert this dependency direction.
  - Every `application/` service/use case depends **exclusively** on `Protocol` interfaces in `domain/ports.py` (own module + `app/shared_kernel/domain/ports.py`), pure domain invariants in `domain/{entities,rules}.py`, and cross-module `public.py` gateways — **zero** `*.infrastructure*` or `*.wiring*` imports (`ARCH504`, enforced across 100% of `app/`).
  - The exact 4-file `APPLICATION_CLI_WIRING_ALLOWLIST` (`outbox_worker_cli.py`, `monthly_close_cli.py`, `anniversary_billing_cli.py`, `retention_worker_cli.py`) may import ONLY `build_*` factories from their own bounded context's `wiring.py` (still zero `*.infrastructure*` imports).
  - Each bounded context exposes a factory-only Composition Root `wiring.py` (`module_wiring`, `<= 80L`, explicit `__all__`, explicit `is not None` injection, `ARCH802`) that wires concrete `infrastructure/` adapters into `application/` services for routers, CLIs, and `public.py`.
- **Strict Modular Monolith Isolation (`ARCH901`):** Every bounded context (`app/platform/<ctx>/`, `app/organization/<ctx>/`, `app/modules/<ctx>/`) is strictly encapsulated. A module may ONLY import:
  1. Its own bounded context,
  2. `app.shared_kernel.*`, or
  3. Another module's exact `public.py` gateway (`app.<group>.<other_ctx>.public`).
  Never import another module's `infrastructure/`, `application/`, `domain/`, `presentation/`, or `wiring.py` internals (neither absolute nor relative `from ...other.*` imports).
- **Public Gateway Contract (`public.py` — `module_public_gateway`, strict `ARCH905`):**
  - The **only** allowed cross-module entrypoint.
  - Returns pure Python DTOs/dataclasses/dicts/primitives — NEVER FastAPI, Pydantic, `sqlalchemy`, `app.shared_kernel.infrastructure.db.*`, `exec_driver_sql`, ORM `models.py` imports, or `ControlBase`/`TenantBase` ORM classes.
  - Accepts an optional keyword-only opaque `conn: TransactionHandle | None = None` (from `app.shared_kernel.domain.ports`) on transactional methods so multi-module workflows (e.g. `commerce` -> `inventory` -> `accounting` -> `audit`) commit or roll back atomically inside the caller's single DB transaction. Infrastructure repositories MUST narrow `conn` fail-closed at method entry via `narrow_connection(conn)` (raising `TypeError` on non-`Connection` handles).
  - Resolves concrete repository/service ports lazily via its own `wiring.py` and exposes batch lookup methods (`get_branches_by_ids`, `get_users_by_ids`, `get_products_by_ids`, `get_branch_stock_map`) to prevent cross-module N+1 queries.
- **Single-Owner SQLAlchemy 2.0 ORM Models (`infrastructure/models.py` — `infrastructure_models`, `ARCH904`):**
  - Dual-plane ORM bases defined in `app/shared_kernel/infrastructure/db/orm.py`:
    - `ControlBase` (`schema="public"`) for control-plane tables.
    - `TenantBase` (`schema="tenant"`) for tenant tables, translated dynamically per transaction via `schema_translate_map={"tenant": safe_schema}` inside `company_session()` / `company_read_only_session()`.
  - Each bounded context owns its own `infrastructure/models.py` (never imported outside that bounded context, except `app/bootstrap/seed.py` for startup demo upserts).
  - **Zero `Base.metadata.create_all()`:** Schema creation and evolution remain exclusively owned by Alembic (`alembic/`).
  - **Zero Raw SQL (`ARCH904`):** All business repositories (`infrastructure_repository`), `infrastructure_models`, `shared_kernel` repositories (`idempotency_repository.py`, `principal_repository.py`), and `app/bootstrap/seed.py` MUST use SQLAlchemy 2.0 ORM (`select`, `insert`, `update`, `delete`, `pg_insert(...).on_conflict_do_nothing/update(...)`) — NEVER `sqlalchemy.text(...)` or `exec_driver_sql(...)`. The **sole** allowlisted repository is `app/organization/isolation/infrastructure/repository.py` (PostgreSQL `pg_tables`/`pg_class`/`pg_roles`/`SAVEPOINT` RLS proof).
- **Zero Reverse Dependencies (`ARCH902` & `ARCH903`):**
  - `app/shared_kernel/**` MUST NEVER import `app.modules.*`, `app.organization.*`, `app.platform.*`, or `app.bootstrap.*` (use `app/shared_kernel/domain/gateway_registry.py` ports wired in `app/bootstrap/app_factory.py`).
  - No runtime module (`app/modules/**`, `app/organization/**`, `app/platform/**`, `app/shared_kernel/**`) may import `app.bootstrap.*`.
- **No Hardcoded Magic Strings:** Centralize role names, permissions, order statuses, queue lanes, and storage bucket kinds in `app/shared_kernel/domain/constants.py` or the owning domain's `domain/constants.py`.
- **Fail-Closed 3-Role DB Access (`ARCH604`):**
  - `admin_transaction()` (`msb_admin`) is strictly allowlisted to `app/shared_kernel/infrastructure/db/*`, `app/platform/companies/infrastructure/repository.py`, and `app/bootstrap/seed.py`.
  - `owner_transaction()` / `owner_company_read_session()` (`msb_owner`) is strictly allowlisted to `app/shared_kernel/infrastructure/db/*`, `app/platform/companies/infrastructure/repository.py`, `app/platform/billing/infrastructure/{owner_billing_repository,owner_retention_repository}.py`, and `app/bootstrap/seed.py`.
  - All runtime tenant queries MUST use `company_session(ctx)` / `company_read_only_session(ctx)` (`app_runtime`, `NOBYPASSRLS`, `FORCE RLS`).
- **Formatting & Typing Gate:** Every function must have full Python type annotations (`mypy app scripts/check_architecture.py` strict) and conform to `ruff format` (line length 100, LF line endings).
- **Container & K8s Readiness:** Keep `/api/health/live` (liveness) and `/api/health/ready` (DB readiness) fast, non-blocking, and free of tenant headers.

## Mandatory File-Role Matrix & Automated AST Enforcement

Every Python file under `app/` (except `__init__.py`) MUST match an allowed architectural role enforced by `scripts/check_architecture.py`. **NEVER create unclassified helper/utility files under `app/`** (`ARCH001`).

| Role | Allowed Path / Filename Pattern | Max Lines | Forbidden Constructs (Rule Codes) |
| :--- | :--- | :---: | :--- |
| **Entrypoint / Bootstrap** | `app/main.py`, `app/bootstrap/app_factory.py`, `app/bootstrap/seed.py` | — | `@router.*`, `BaseModel` subclasses, and direct `*_repository` imports (`ARCH801`); `sqlalchemy`/DB session calls forbidden in `main.py` and `app_factory.py`; `text()`/`exec_driver_sql()` forbidden in `seed.py` (`ARCH904`) |
| **`module_wiring`** | `app/shared_kernel/wiring.py`, `app/platform/wiring.py`, `app/{modules,organization,platform}/<ctx>/wiring.py` | `<= 80L` | Factory functions only: forbids class definitions, `fastapi`, `pydantic`/`pydantic_settings`/`BaseModel`, `@router.*`, `sqlalchemy`, DB session/engine/package/wildcard imports, and DB/raw-SQL calls (`ARCH802`); respects `ARCH901`–`ARCH903` |
| **`module_public_gateway`** | `app/{modules,organization,platform}/<ctx>/public.py` | — | `fastapi`, `pydantic`/`BaseModel`, `@router.*`, `sqlalchemy`, `shared_kernel.infrastructure.db.*`, DB session calls/`exec_driver_sql()`, ORM `models.py` imports, or `ControlBase`/`TenantBase` ORM classes (`ARCH905`), cross-module internal imports (`ARCH901`), `app.bootstrap.*` (`ARCH903`) |
| **`presentation_router`** | `**/presentation/router.py`, `**/presentation/*_router.py` | `<= 260L` | `BaseModel`/`create_model()`/schema subclasses (`ARCH101`), `@field_validator`/`@model_validator` (`ARCH102`), `sqlalchemy`/DB session calls (`ARCH103`), `*Repository` classes (`ARCH104`), direct repository/DB/wildcard `infrastructure` imports (`ARCH105`), cross-module internals (`ARCH901`) |
| **`presentation_schemas`** | `**/presentation/schemas.py`, `**/presentation/*_schemas.py` | `<= 260L` | `fastapi` imports (`ARCH201`), `@router.*` decorators (`ARCH202`), `sqlalchemy`/DB session calls, `*Repository` classes, or repository/DB/wildcard `infrastructure` imports (`ARCH203`), cross-module internals (`ARCH901`) |
| **`presentation_validators`** | `**/presentation/validators.py`, `**/presentation/*_validators.py` | `<= 180L` | `APIRouter`/`FastAPI`/`@router.*` (`ARCH301`), `BaseModel` subclasses (`ARCH302`), `sqlalchemy`/DB session calls, `*Repository` classes, or repository/DB/wildcard `infrastructure` imports (`ARCH303`), cross-module internals (`ARCH901`) |
| **`presentation_dependencies`** | `**/presentation/dependencies.py`, `app/shared_kernel/presentation/idempotency.py` | `<= 220L` | `sqlalchemy`/DB session calls, `BaseModel` subclasses (`ARCH401`) |
| **`presentation_exception_handlers`** | `app/shared_kernel/presentation/exception_handlers.py` | `<= 120L` | `sqlalchemy`/DB session calls, `BaseModel` subclasses (`ARCH402`) |
| **`application`** | `**/application/{service,*_service,use_cases,*_cli}.py` | — | `fastapi` imports or `@router.*` decorators (`ARCH501`), `pydantic` imports or `BaseModel` subclasses (`ARCH502`), `sqlalchemy`/DB session calls (`ARCH503`), ANY `*.infrastructure*` or `*.wiring*` import (`ARCH504`, 4-file `APPLICATION_CLI_WIRING_ALLOWLIST` permits own `build_*` only), cross-module internals (`ARCH901`), `app.bootstrap.*` (`ARCH903`) |
| **`infrastructure_repository`** | `**/infrastructure/{repository,*_repository}.py` | — | `fastapi` (`ARCH601`), `pydantic`/`BaseModel` (`ARCH602`), `@router.*` (`ARCH603`), `admin_transaction()`/`owner_transaction()` outside allowlists (`ARCH604`), cross-module internals (`ARCH901`), `text()`/`exec_driver_sql()` outside `isolation/infrastructure/repository.py` (`ARCH904`) |
| **`infrastructure_models`** | `**/infrastructure/{models,*_models}.py`, `app/shared_kernel/infrastructure/db/{models,*_models}.py` | — | `fastapi` (`ARCH601`), `pydantic`/`BaseModel` (`ARCH602`), `@router.*` (`ARCH603`), DB session calls (`ARCH604`), `text()`/`exec_driver_sql()` (`ARCH904`), cross-module internals (`ARCH901`) |
| **`shared_infrastructure`** | `app/shared_kernel/infrastructure/config.py`, `app/shared_kernel/infrastructure/{cache,cloud,db,mail,observability,payment,realtime,security}/*.py` | — | `fastapi`, `BaseModel` (`BaseSettings` allowed in `config.py`), `@router.*` (`ARCH605`), `admin_transaction()`/`owner_transaction()` outside `db/*` (`ARCH604`), reverse imports into modules/org/platform/bootstrap (`ARCH902`/`ARCH903`) |
| **`domain`** | `**/domain/{constants,entities,value_objects,exceptions,ports,rules,gateway_registry}.py` | — | `fastapi`/`sqlalchemy`/`pydantic`/`pydantic_settings` imports (`ARCH701`), outer-layer `app.*.{application,infrastructure,presentation}` imports (`ARCH702`), cross-module internals (`ARCH901`) |

### Strict Clean Architecture & Modular Monolith CI Rules (`ARCH504`, `ARCH802`, `ARCH901`–`ARCH905`)

| Rule | Scope | Mechanical Guarantee |
| :--- | :--- | :--- |
| **`ARCH504`** | 100% of `application` files across `app/` | Zero `*.infrastructure*` or `*.wiring*` imports (100% DIP via `domain/ports.py`); exact 4-file `APPLICATION_CLI_WIRING_ALLOWLIST` may import `build_*` from own `wiring.py` only. |
| **`ARCH802`** | 100% of `module_wiring` (`wiring.py`) files | Max 80 lines (`ARCH002`), factory functions only (zero classes, FastAPI, Pydantic, `sqlalchemy`, DB session/engine/package/wildcard imports, or DB calls). |
| **`ARCH901`** | All `app/{modules,organization,platform}/**` | Only own context, `app.shared_kernel.*`, or `app.<group>.<other>.public` may be imported (blocks absolute, relative `from ...other.*`, and package-level cross-module imports). |
| **`ARCH902`** | All `app/shared_kernel/**` | Zero reverse dependencies on `app.modules.*`, `app.organization.*`, `app.platform.*`, or `app.bootstrap.*`. |
| **`ARCH903`** | All runtime modules (`modules`, `organization`, `platform`, `shared_kernel`) | Zero imports of `app.bootstrap.*`. |
| **`ARCH904`** | All `infrastructure_repository`, `infrastructure_models`, `idempotency_repository.py`, `principal_repository.py`, and `app/bootstrap/seed.py` | Zero `sqlalchemy.text(...)` or `exec_driver_sql(...)` calls (sole allowlist: `app/organization/isolation/infrastructure/repository.py`). |
| **`ARCH905`** | 100% of `module_public_gateway` (`public.py`) | Zero FastAPI, Pydantic, `sqlalchemy`, `shared_kernel.infrastructure.db.*`, DB session calls/`exec_driver_sql()`, ORM `models.py` imports, or `ControlBase`/`TenantBase` ORM classes (`TransactionHandle` only). |

### Mandatory Agent Pre-Commit Gate

Every AI agent **MUST** run the AST architecture scanner before committing **any** backend change:

```bash
python scripts/check_architecture.py
```

And pass all strict CI checks before finishing:

```bash
python scripts/check_architecture.py && ruff format --check . && ruff check . && mypy app scripts/check_architecture.py && pytest -v
```
