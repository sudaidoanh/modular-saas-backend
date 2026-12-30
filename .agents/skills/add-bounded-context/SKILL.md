---
name: add-bounded-context
description: Step-by-step workflow to add or refactor a DDD Bounded Context with strict Clean Architecture file-role separation, per-domain tests, and AST/CI verification in modular-saas-backend.
---

# Adding a DDD Bounded Context (`modular-saas-backend`)

Follow these steps whenever adding or refactoring a bounded context under the 3-tier architecture (`app/platform/<context>/`, `app/organization/<context>/`, or `app/modules/<context>/`):

1. **Classify the Bounded Context** in `docs/DOMAINS.md`:
   - Choose the tier (`app/platform/` Control Plane, `app/organization/` Company Workspace Core, or `app/modules/` Subscription-Gated Composable Module).
   - Document DDD Type (Core, Supporting, or Generic), Storage Boundary (`public` vs `company_<slug>` with `FORCE RLS`), Runtime Workload (API vs Worker vs CronJob), and key business invariants.
2. **Create Strict File-Role Clean Architecture Layers** (every file MUST match a classified role in `.gemini/rules/backend-ddd.md` — never create unclassified helper files under `app/`):
   - `<tier>/<context>/domain/` — Pure Python (`constants.py`, `entities.py`, `value_objects.py`, `exceptions.py`, `ports.py`, `rules.py`). Zero FastAPI, SQLAlchemy, Pydantic, or outer-layer imports.
   - `<tier>/<context>/application/service.py` (or `*_service.py`, `use_cases.py`, `*_cli.py`) — Orchestration & use-case logic accepting domain/repository ports. Zero FastAPI, `@router.*`, `pydantic`/`BaseModel`, or SQLAlchemy/DB session calls.
   - `<tier>/<context>/infrastructure/repository.py` (or `*_repository.py`) — SQLAlchemy persistence using `company_session(ctx)` or `control_session()` (never `admin_transaction()` outside the allowlist: `app/shared_kernel/infrastructure/db/*`, `app/platform/companies/infrastructure/repository.py`, `app/bootstrap/seed.py`). Zero FastAPI or `pydantic`/`BaseModel`.
   - `<tier>/<context>/presentation/schemas.py` (or `*_schemas.py`, `<= 260L`) — Pydantic `BaseModel` request/response DTOs and `@field_validator`/`@model_validator` hooks. Zero FastAPI, SQLAlchemy, or repository/DB infrastructure imports.
   - `<tier>/<context>/presentation/validators.py` (or `*_validators.py`, `<= 180L`, optional) — Imperative request/upload validators raising `ValidationError`/`AuthorizationError` (or presentation scope guards) mapped via `raise_http_from_domain`. No `APIRouter`/`FastAPI`, `BaseModel`, or DB/repository access.
   - `<tier>/<context>/presentation/router.py` (or `*_router.py`, `<= 260L`) — Thin FastAPI `APIRouter` delegating exclusively to `application/` services and guarding composable modules with `require_module_enabled(ModuleKey.<NAME>)`. No `BaseModel`/`create_model()`/schema subclasses, no SQLAlchemy/DB calls, and no repository/DB/wildcard infrastructure imports.
3. **Wire Router** in `app/bootstrap/app_factory.py` (and add tenant DDL + `FORCE RLS` migration in `app/shared_kernel/infrastructure/db/` if introducing new tables).
4. **Add Per-Context Tests** under `tests/<tier>/test_<context>.py` covering happy paths, RBAC & module entitlement rejections, branch scoping, and cross-company isolation.
5. **Run Mandatory Architecture & CI Gates Locally:**
   ```bash
   python scripts/check_architecture.py && ruff format --check . && ruff check . && mypy app scripts/check_architecture.py && pytest -v
   ```
