# ADR-002: Strict Modular Monolith + 100% Clean Architecture Enforced by AST CI Gate

**Status:** Accepted

## Context
Our platform spans 22 bounded contexts across Platform Control Plane, Organization Core, and 7 interlocking Business Modules (e.g., an Order spans Commerce → Inventory → Payments → Accounting → 1% Billing → Audit). Splitting into 22 microservices prematurely adds distributed transaction (Saga) complexity, network latency, and DevOps overhead; conversely, an undisciplined monolith quickly degrades into a "Big Ball of Mud" with cross-table SQL joins and circular imports.

## Options Considered
1. **Early Microservices (22 services):** High operational overhead, distributed debugging pain, eventual consistency everywhere for workflows that naturally want ACID guarantees.
2. **Conventional Layered Monolith (convention-only):** Fast at first, but boundaries erode over time under deadline pressure or AI-assisted edits.
3. **Strict Modular Monolith + 100% Clean Architecture + Automated AST Gate (Chosen):** Single deployable OCI image with 22 hard-isolated bounded contexts communicating strictly via `public.py` gateways (`TransactionHandle` for shared ACID transactions), 100% Dependency Inversion inside each module (`domain/` ← `application/` ← `wiring.py` ← `presentation/` / `infrastructure/`), and 100% SQLAlchemy 2.0 ORM (`ARCH904`).

## Decision
We enforce every architectural rule mechanically in CI via [`scripts/check_architecture.py`](../../scripts/check_architecture.py) (`ARCH001`–`ARCH905`, zero external dependencies, runs in `< 1s` across 251 files):
- `ARCH504`: Zero `*.infrastructure*` or `*.wiring*` imports in `application/` (except 4 allowlisted K8s CLI entrypoints importing `build_*` only).
- `ARCH802`: Per-module `wiring.py` Composition Root capped at `<= 80` lines, pure factory functions only.
- `ARCH901`–`ARCH905`: Zero cross-module internal imports, zero `shared_kernel` reverse dependencies, zero raw `text()` in business repositories, and zero `sqlalchemy` in `public.py` gateways.

## Consequences
- **Positive:** Single-DB ACID transactions across modules today, zero-DB millisecond unit tests for core domains, and clean microservice extraction tomorrow (swap a module's `public.py` internals to HTTP/gRPC without touching callers). AI coding agents cannot silently erode boundaries because CI fails immediately.
- **Trade-offs:** Slightly more upfront files per module (`domain/ports.py`, `wiring.py`, `public.py`) compared to a quick prototype.
