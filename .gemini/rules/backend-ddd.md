# Backend DDD & Clean Architecture Rules

- **Layer Dependency Rule:** `presentation` -> `application` -> `domain` <- `infrastructure`. Never invert this dependency direction.
- **No Cross-Domain Table Coupling:** A bounded context repository may only query tables belonging to its own domain inside the active `company_<slug>` schema (or read-only projections via explicit application service interfaces).
- **No Hardcoded Magic Strings:** Centralize role names, permissions, order statuses, queue lanes, and storage bucket kinds in `app/shared_kernel/domain/constants.py` or the owning domain's `domain/constants.py`.
- **Fail-Closed DB Access:** `admin_transaction()` is strictly reserved for the allowlist matching `scripts/check_architecture.py`: `app/shared_kernel/infrastructure/db/*`, `app/platform/companies/infrastructure/repository.py`, and `app/bootstrap/seed.py`. Never use `admin_transaction()` for runtime tenant reads/writes.
- **Formatting & Typing Gate:** Every function must have full Python type annotations (`mypy app scripts/check_architecture.py` strict) and conform to `ruff format` (line length 100, LF line endings).
- **Container & K8s Readiness:** Keep `/api/health/live` (liveness) and `/api/health/ready` (DB readiness) fast, non-blocking, and free of tenant headers.

## Mandatory File-Role Matrix & Automated AST Enforcement

Every Python file under `app/` (except `__init__.py`) MUST match an allowed architectural role enforced by `scripts/check_architecture.py`. **NEVER create unclassified helper/utility files under `app/`** (`ARCH001`).

| Role | Allowed Path / Filename Pattern | Max Lines | Forbidden Constructs (Rule Codes) |
| :--- | :--- | :---: | :--- |
| **Entrypoint / Bootstrap** | `app/main.py`, `app/bootstrap/app_factory.py`, `app/bootstrap/seed.py` | — | `@router.*` decorators and `BaseModel` subclasses (`ARCH801`); `sqlalchemy`/DB session calls forbidden in `app/main.py` and `app/bootstrap/app_factory.py` (`app/bootstrap/seed.py` allowlisted for startup DB seeding) |
| **`presentation_router`** | `**/presentation/router.py`, `**/presentation/*_router.py` | `<= 260L` | `BaseModel` subclasses, `create_model()`, or presentation schema subclasses (`ARCH101`), `@field_validator`/`@model_validator` (`ARCH102`), `sqlalchemy`/DB session calls `text`/`company_session`/`control_session`/`admin_transaction` (`ARCH103`), `*Repository` classes (`ARCH104`), direct repository, package-level `infrastructure`, wildcard `*.infrastructure*`, or `app.shared_kernel.infrastructure.db*` imports (`ARCH105`) |
| **`presentation_schemas`** | `**/presentation/schemas.py`, `**/presentation/*_schemas.py` | `<= 260L` | `fastapi` imports (`ARCH201`), `@router.*` decorators (`ARCH202`), `sqlalchemy`/DB session calls, `*Repository` classes, or repository/DB/wildcard `infrastructure` imports (`ARCH203`) |
| **`presentation_validators`** | `**/presentation/validators.py`, `**/presentation/*_validators.py` | `<= 180L` | `APIRouter`/`FastAPI`/`@router.*` (`ARCH301`), `BaseModel` subclasses (`ARCH302`), `sqlalchemy`/DB session calls, `*Repository` classes, or repository/DB/wildcard `infrastructure` imports (`ARCH303`) |
| **`presentation_dependencies`** | `**/presentation/dependencies.py` | `<= 220L` | `sqlalchemy`/DB session calls, `BaseModel` subclasses (`ARCH401`) |
| **`presentation_exception_handlers`** | `app/shared_kernel/presentation/exception_handlers.py` | `<= 120L` | `sqlalchemy`/DB session calls, `BaseModel` subclasses (`ARCH402`) |
| **`application`** | `**/application/service.py`, `*_service.py`, `use_cases.py`, `*_cli.py` | — | `fastapi` imports or `@router.*` decorators (`ARCH501`), `pydantic` imports or `BaseModel` subclasses (`ARCH502`), `sqlalchemy`/DB session calls (`ARCH503`) |
| **`infrastructure_repository`** | `**/infrastructure/repository.py`, `**/infrastructure/*_repository.py` | — | `fastapi` imports (`ARCH601`), `pydantic` imports or `BaseModel` subclasses (`ARCH602`), `@router.*` decorators (`ARCH603`), `admin_transaction()` outside allowlist (`app/shared_kernel/infrastructure/db/*`, `app/platform/companies/infrastructure/repository.py`, `app/bootstrap/seed.py`) (`ARCH604`) |
| **`shared_infrastructure`** | `app/shared_kernel/infrastructure/config.py`, `app/shared_kernel/infrastructure/{cloud,db,mail,payment,security}/*.py` | — | `fastapi` imports, `BaseModel` subclasses (`BaseSettings` allowed in `config.py`), `@router.*` decorators (`ARCH605`), `admin_transaction()` outside `app/shared_kernel/infrastructure/db/*` (`ARCH604`) |
| **`domain`** | `**/domain/{constants,entities,value_objects,exceptions,ports,rules}.py` | — | `fastapi`/`sqlalchemy`/`pydantic`/`pydantic_settings` imports (`ARCH701`), outer-layer `app.*.{application,infrastructure,presentation}` imports (`ARCH702`) |

### Mandatory Agent Pre-Commit Gate

Every AI agent **MUST** run the AST architecture scanner before committing **any** backend change:

```bash
python scripts/check_architecture.py
```

And pass all strict CI checks before finishing:

```bash
python scripts/check_architecture.py && ruff format --check . && ruff check . && mypy app scripts/check_architecture.py && pytest -v
```
