---
name: add-bounded-context
description: Step-by-step workflow to add or refactor a DDD Bounded Context with Clean Architecture layers, per-domain tests, and CI verification in tenant-commerce-backend.
---

# Adding a DDD Bounded Context

Follow these steps whenever adding a new business domain under `app/domains/<context_name>/`:

1. **Classify the Domain** in `docs/DOMAINS.md` (Core, Supporting, or Generic; Storage boundary: `public` vs `tenant_<slug>`; Runtime tier: API vs Worker).
2. **Create Clean Architecture Layers:**
   - `app/domains/<context>/domain/` — Pure entities, value objects, constants, and repository protocols (`Protocol`).
   - `app/domains/<context>/application/` — Focused use-case classes/functions accepting domain ports.
   - `app/domains/<context>/infrastructure/` — SQLAlchemy repositories using `tenant_session()` (never `admin_transaction()` for runtime queries).
   - `app/domains/<context>/presentation/` — Thin FastAPI `APIRouter` and Pydantic request/response schemas.
3. **Wire Router** in `app/bootstrap/app_factory.py`.
4. **Add Per-Domain Tests** under `tests/domains/<context>/test_<context>.py` covering happy paths, RBAC rejections, and tenant isolation.
5. **Run Full CI Gates Locally:**
   ```bash
   ruff format --check . && ruff check . && mypy app && pytest -v
   ```
