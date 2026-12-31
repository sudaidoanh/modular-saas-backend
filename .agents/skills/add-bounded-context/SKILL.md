---
name: add-bounded-context
description: Step-by-step workflow to add or refactor a DDD Bounded Context with strict Modular Monolith isolation, SQLAlchemy 2.0 ORM, per-domain tests, and AST/CI verification in modular-saas-backend.
---

# Adding a DDD Bounded Context (`modular-saas-backend`)

Follow these steps whenever adding or refactoring a bounded context under the 3-tier architecture (`app/platform/<context>/`, `app/organization/<context>/`, or `app/modules/<context>/`):

1. **Classify the Bounded Context** in `docs/DOMAINS.md`:
   - Choose the tier (`app/platform/` Control Plane, `app/organization/` Company Workspace Core, or `app/modules/` Subscription-Gated Composable Module).
   - Document DDD Type (Core, Supporting, or Generic), Storage Boundary (`public` vs `company_<slug>` with `FORCE RLS`), Runtime Workload (API vs Worker vs CronJob), and key business invariants.
2. **Create Strict File-Role Clean Architecture Layers** (every file MUST match a classified role in `.gemini/rules/backend-ddd.md` — never create unclassified helper files under `app/`):
   - `<tier>/<context>/domain/` — Pure Python (`constants.py`, `entities.py`, `value_objects.py`, `exceptions.py`, `ports.py`, `rules.py`). Zero FastAPI, SQLAlchemy, Pydantic, or outer-layer imports.
   - `<tier>/<context>/infrastructure/models.py` (`infrastructure_models`) — Single-owner SQLAlchemy 2.0 declarative models inheriting `ControlBase` (`public.*`) or `TenantBase` (`tenant.*` translated via `schema_translate_map`). Never import another context's `models.py` and never call `create_all()`.
   - `<tier>/<context>/infrastructure/repository.py` (or `*_repository.py`) — 100% SQLAlchemy 2.0 ORM persistence (`select`, `insert`, `update`, `delete`, `pg_insert`) using `company_session(ctx)` or `control_session()`. Zero `sqlalchemy.text(...)` or `exec_driver_sql(...)` (`ARCH904`), zero FastAPI or `pydantic`/`BaseModel`, and never call `admin_transaction()`/`owner_transaction()` outside allowlists (`ARCH604`).
   - `<tier>/<context>/public.py` (`module_public_gateway`, `ARCH905`) — The **only** cross-module entrypoint for other bounded contexts. Expose pure DTO/dict/primitive functions (with optional `conn: Connection | None = None` for atomic transactions and batch lookup helpers to avoid N+1). Zero FastAPI, Pydantic, `text()`/`exec_driver_sql()`, or ORM model imports/exports.
   - `<tier>/<context>/application/service.py` (or `*_service.py`, `use_cases.py`, `*_cli.py`) — Orchestration & use-case logic calling only its own context, `shared_kernel`, or other modules' `public.py` gateways (`ARCH901`). Zero FastAPI, `@router.*`, `pydantic`/`BaseModel`, or SQLAlchemy/DB session calls.
   - `<tier>/<context>/presentation/schemas.py` (or `*_schemas.py`, `<= 260L`) — Pydantic `BaseModel` request/response DTOs and `@field_validator`/`@model_validator` hooks. Zero FastAPI, SQLAlchemy, or repository/DB infrastructure imports.
   - `<tier>/<context>/presentation/validators.py` (or `*_validators.py`, `<= 180L`, optional) — Imperative request/upload validators raising `ValidationError`/`AuthorizationError` mapped via `raise_http_from_domain`. No `APIRouter`/`FastAPI`, `BaseModel`, or DB/repository access.
   - `<tier>/<context>/presentation/router.py` (or `*_router.py`, `<= 260L`) — Thin FastAPI `APIRouter` delegating exclusively to `application/` services and guarding composable modules with `require_module_enabled(ModuleKey.<NAME>)`. No `BaseModel`/`create_model()`/schema subclasses, no SQLAlchemy/DB calls, and no repository/DB/wildcard infrastructure imports.
3. **Wire Router & Alembic Migrations:** Mount router in `app/bootstrap/app_factory.py` and add Alembic migration revision(s) (`alembic/versions/`) with `FORCE RLS` if introducing new tables.
4. **Add Per-Context Tests** under `tests/<tier>/test_<context>.py` covering happy paths, RBAC & module entitlement rejections, branch scoping, and cross-company isolation.
5. **Run Mandatory Architecture & CI Gates Locally:**
   ```bash
   python scripts/check_architecture.py && ruff format --check . && ruff check . && mypy app scripts/check_architecture.py && pytest -v
   ```
