from __future__ import annotations

import argparse
import ast
import sys
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

MAX_LINES_BY_ROLE: dict[str, int] = {
    "presentation_router": 260,
    "presentation_schemas": 260,
    "presentation_validators": 180,
    "presentation_dependencies": 220,
    "presentation_exception_handlers": 120,
    "module_wiring": 80,
}

# Staged Strict Clean Architecture rollout gates (Waves 2-3 opt-in; Wave 4 locks to ("app/",)).
STRICT_CLEAN_APP_PREFIXES: tuple[str, ...] = ("app/modules/", "app/organization/")
STRICT_PUBLIC_NO_SQLALCHEMY_PREFIXES: tuple[str, ...] = ("app/modules/", "app/organization/")

# Explicit process Composition Root CLI entrypoints permitted to import build_* from own wiring.py.
APPLICATION_CLI_WIRING_ALLOWLIST: frozenset[str] = frozenset(
    {
        "app/organization/audit/application/outbox_worker_cli.py",
        "app/platform/billing/application/monthly_close_cli.py",
        "app/platform/billing/application/anniversary_billing_cli.py",
        "app/platform/billing/application/retention_worker_cli.py",
    }
)

DOMAIN_ALLOWED_FILENAMES: frozenset[str] = frozenset(
    {
        "constants.py",
        "entities.py",
        "value_objects.py",
        "exceptions.py",
        "ports.py",
        "rules.py",
        "gateway_registry.py",
    }
)

MODULE_GROUPS: frozenset[str] = frozenset(
    {
        "modules",
        "organization",
        "platform",
    }
)

SHARED_KERNEL_FORBIDDEN_APPS: frozenset[str] = frozenset(
    {
        "modules",
        "organization",
        "platform",
        "bootstrap",
    }
)

MODULE_LAYER_DIRS: frozenset[str] = frozenset(
    {
        "application",
        "presentation",
        "infrastructure",
        "domain",
    }
)

RUNTIME_APP_GROUPS: frozenset[str] = MODULE_GROUPS | frozenset({"shared_kernel"})

NO_RAW_TEXT_FILES: frozenset[str] = frozenset(
    {
        "app/bootstrap/seed.py",
        "app/shared_kernel/infrastructure/db/idempotency_repository.py",
        "app/shared_kernel/infrastructure/security/principal_repository.py",
    }
)

RAW_SQL_PLUMBING_ALLOWLIST: frozenset[str] = frozenset(
    {
        "app/organization/isolation/infrastructure/repository.py",
    }
)

DB_SESSION_ONLY_CALLS: frozenset[str] = frozenset(
    {
        "company_session",
        "company_read_only_session",
        "control_session",
        "control_read_session",
        "admin_transaction",
        "owner_transaction",
        "owner_company_read_session",
    }
)

ORM_BASE_NAMES: frozenset[str] = frozenset(
    {
        "ControlBase",
        "TenantBase",
        "DeclarativeBase",
    }
)

SHARED_INFRA_ALLOWED_SUBDIRS: frozenset[str] = frozenset(
    {
        "cache",
        "cloud",
        "db",
        "mail",
        "observability",
        "payment",
        "realtime",
        "security",
    }
)

CONTROL_PLANE_ADMIN_TX_ALLOWLIST: frozenset[str] = frozenset(
    {
        "app/platform/companies/infrastructure/repository.py",
    }
)

OWNER_TX_REPO_ALLOWLIST: frozenset[str] = frozenset(
    {
        "app/platform/companies/infrastructure/repository.py",
        "app/platform/billing/infrastructure/owner_billing_repository.py",
        "app/platform/billing/infrastructure/owner_retention_repository.py",
    }
)

SHARED_INFRA_ADMIN_TX_ALLOWLIST_PREFIX: str = "app/shared_kernel/infrastructure/db/"

BOOTSTRAP_DB_ALLOWLIST: frozenset[str] = frozenset(
    {
        "app/bootstrap/seed.py",
    }
)

ALL_DB_SESSION_CALLS: frozenset[str] = frozenset(
    {
        "text",
        "company_session",
        "company_read_only_session",
        "control_session",
        "control_read_session",
        "admin_transaction",
        "owner_transaction",
        "owner_company_read_session",
    }
)

OWNER_TX_CALLS: frozenset[str] = frozenset(
    {
        "owner_transaction",
        "owner_company_read_session",
    }
)

OUTER_LAYER_SEGMENTS: frozenset[str] = frozenset(
    {
        "application",
        "infrastructure",
        "presentation",
    }
)


@dataclass(frozen=True)
class Violation:
    file: str
    line: int
    rule: str
    message: str


@dataclass(frozen=True)
class _ImportEntry:
    lineno: int
    resolved_module: str
    imported_name: str
    local_name: str
    is_from: bool
    level: int

    @property
    def top_package(self) -> str:
        target = self.resolved_module if self.is_from else self.imported_name
        return target.split(".", 1)[0] if target else ""


def _normalize_rel_path(rel_path: str) -> str:
    norm = rel_path.replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    return norm.lstrip("/")


def classify_file(rel_path: str) -> str | None:
    """Return the architectural role for an app/**/*.py file, or None if unclassified."""
    norm = _normalize_rel_path(rel_path)
    parts = PurePosixPath(norm).parts
    if len(parts) < 2 or parts[0] != "app" or not parts[-1].endswith(".py"):
        return None

    filename = parts[-1]
    if filename == "__init__.py":
        return None

    if norm == "app/main.py":
        return "entrypoint"

    if norm in {"app/bootstrap/app_factory.py", "app/bootstrap/seed.py"}:
        return "bootstrap"

    if parts[:3] == ("app", "shared_kernel", "infrastructure"):
        if len(parts) == 4 and filename == "config.py":
            return "shared_infrastructure"
        if len(parts) == 5 and parts[3] in SHARED_INFRA_ALLOWED_SUBDIRS:
            if parts[3] == "db" and (
                filename == "models.py"
                or (filename.endswith("_models.py") and filename != "_models.py")
            ):
                return "infrastructure_models"
            return "shared_infrastructure"
        return None

    if norm in {"app/shared_kernel/wiring.py", "app/platform/wiring.py"} or (
        len(parts) == 4
        and parts[1] in MODULE_GROUPS
        and parts[2] not in MODULE_LAYER_DIRS
        and filename == "wiring.py"
    ):
        return "module_wiring"

    if len(parts) == 4 and parts[1] in MODULE_GROUPS and filename == "public.py":
        return "module_public_gateway"

    if norm == "app/shared_kernel/presentation/exception_handlers.py":
        return "presentation_exception_handlers"

    if norm == "app/shared_kernel/presentation/idempotency.py":
        return "presentation_dependencies"

    if len(parts) >= 3:
        parent = parts[-2]
        if parent == "presentation":
            if filename == "dependencies.py":
                return "presentation_dependencies"
            if filename == "router.py" or (
                filename.endswith("_router.py") and filename != "_router.py"
            ):
                return "presentation_router"
            if filename == "schemas.py" or (
                filename.endswith("_schemas.py") and filename != "_schemas.py"
            ):
                return "presentation_schemas"
            if filename == "validators.py" or (
                filename.endswith("_validators.py") and filename != "_validators.py"
            ):
                return "presentation_validators"
            return None

        if parent == "application":
            if (
                filename in {"service.py", "use_cases.py"}
                or (filename.endswith("_service.py") and filename != "_service.py")
                or (filename.endswith("_cli.py") and filename != "_cli.py")
            ):
                return "application"
            return None

        if parent == "infrastructure":
            if filename == "repository.py" or (
                filename.endswith("_repository.py") and filename != "_repository.py"
            ):
                return "infrastructure_repository"
            if filename == "models.py" or (
                filename.endswith("_models.py") and filename != "_models.py"
            ):
                return "infrastructure_models"
            return None

        if parent == "domain":
            if filename in DOMAIN_ALLOWED_FILENAMES:
                return "domain"
            return None

    return None


def _resolve_import_from_module(norm_rel: str, module: str | None, level: int) -> str:
    if level == 0:
        return module or ""
    pkg_parts = PurePosixPath(norm_rel).parts[:-1]
    trim = level - 1
    base = pkg_parts[: len(pkg_parts) - trim] if trim <= len(pkg_parts) else ()
    mod_parts = tuple(module.split(".")) if module else ()
    return ".".join((*base, *mod_parts))


def _extract_dotted(expr: ast.expr) -> list[str] | None:
    if isinstance(expr, ast.Subscript):
        return _extract_dotted(expr.value)
    if isinstance(expr, ast.Name):
        return [expr.id]
    if isinstance(expr, ast.Attribute):
        prefix = _extract_dotted(expr.value)
        if prefix is not None:
            return [*prefix, expr.attr]
    return None


def _resolve_candidates(expr: ast.expr, symbol_map: dict[str, set[str]]) -> set[str]:
    parts = _extract_dotted(expr)
    if not parts:
        return set()
    candidates = {".".join(parts)}
    head, *tail = parts
    for fqn in symbol_map.get(head, set()):
        candidates.add(".".join([fqn, *tail]))
    return candidates


def _collect_imports_and_symbols(
    tree: ast.AST, norm_rel: str
) -> tuple[list[_ImportEntry], dict[str, set[str]], set[str]]:
    imports: list[_ImportEntry] = []
    symbol_map: dict[str, set[str]] = {}

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                local_name = alias.asname or alias.name.split(".", 1)[0]
                fqn = alias.name if alias.asname else local_name
                imports.append(
                    _ImportEntry(
                        lineno=node.lineno,
                        resolved_module=alias.name,
                        imported_name=alias.name,
                        local_name=local_name,
                        is_from=False,
                        level=0,
                    )
                )
                symbol_map.setdefault(local_name, set()).add(fqn)
        elif isinstance(node, ast.ImportFrom):
            resolved_mod = _resolve_import_from_module(norm_rel, node.module, node.level)
            for alias in node.names:
                local_name = alias.asname or alias.name
                fqn = f"{resolved_mod}.{alias.name}" if resolved_mod else alias.name
                imports.append(
                    _ImportEntry(
                        lineno=node.lineno,
                        resolved_module=resolved_mod,
                        imported_name=alias.name,
                        local_name=local_name,
                        is_from=True,
                        level=node.level,
                    )
                )
                if alias.name != "*":
                    symbol_map.setdefault(local_name, set()).add(fqn)

    router_vars: set[str] = set()
    for node in ast.walk(tree):
        targets: list[ast.expr] = []
        value: ast.expr | None = None
        if isinstance(node, ast.Assign):
            targets = list(node.targets)
            value = node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets = [node.target]
            value = node.value

        if value is None:
            continue

        for target in targets:
            if not isinstance(target, ast.Name):
                continue
            if isinstance(value, ast.Call):
                call_cands = _resolve_candidates(value.func, symbol_map)
                if any(c == "APIRouter" or c.endswith(".APIRouter") for c in call_cands):
                    router_vars.add(target.id)
            else:
                val_cands = _resolve_candidates(value, symbol_map)
                if val_cands:
                    symbol_map.setdefault(target.id, set()).update(val_cands)

    return imports, symbol_map, router_vars


def _is_basemodel_ref(expr: ast.expr, symbol_map: dict[str, set[str]]) -> bool:
    candidates = _resolve_candidates(expr, symbol_map)
    return any(
        c == "BaseModel" or (c.startswith("pydantic.") and c.endswith(".BaseModel"))
        for c in candidates
    )


def _is_pydantic_validator_decorator(dec: ast.expr, symbol_map: dict[str, set[str]]) -> bool:
    target = dec.func if isinstance(dec, ast.Call) else dec
    candidates = _resolve_candidates(target, symbol_map)
    return any(
        c in {"field_validator", "model_validator"}
        or c.endswith(".field_validator")
        or c.endswith(".model_validator")
        for c in candidates
    )


def _is_schema_module_ref(expr: ast.expr, symbol_map: dict[str, set[str]]) -> bool:
    for cand in _resolve_candidates(expr, symbol_map):
        segs = [s for s in cand.split(".") if s]
        for idx, seg in enumerate(segs[:-1]):
            if seg == "presentation":
                nxt = segs[idx + 1]
                if nxt == "schemas" or (nxt.endswith("_schemas") and nxt != "_schemas"):
                    return True
    return False


def _is_create_model_call(call: ast.Call, symbol_map: dict[str, set[str]]) -> bool:
    candidates = _resolve_candidates(call.func, symbol_map)
    return any(
        c == "create_model"
        or c == "pydantic.create_model"
        or (c.startswith("pydantic.") and c.endswith(".create_model"))
        for c in candidates
    )


def _is_router_decorator(dec: ast.expr, router_vars: set[str]) -> bool:
    target = dec.func if isinstance(dec, ast.Call) else dec
    if not isinstance(target, ast.Attribute):
        return False
    parts = _extract_dotted(target)
    if not parts or len(parts) < 2:
        return False
    return parts[0] in router_vars or any(
        p == "router" or p.endswith("_router") for p in parts[:-1]
    )


def _match_forbidden_db_call(
    call: ast.Call,
    symbol_map: dict[str, set[str]],
    forbidden_names: frozenset[str],
) -> str | None:
    parts = _extract_dotted(call.func)
    if not parts:
        return None
    candidates = _resolve_candidates(call.func, symbol_map)
    if "text" in forbidden_names and (
        parts == ["text"]
        or any(c.startswith("sqlalchemy.") and c.endswith(".text") for c in candidates)
    ):
        return "text"
    for name in (
        "company_session",
        "company_read_only_session",
        "control_session",
        "control_read_session",
        "admin_transaction",
        "owner_transaction",
        "owner_company_read_session",
    ):
        if name in forbidden_names and (
            parts[-1] == name or any(c == name or c.endswith(f".{name}") for c in candidates)
        ):
            return name
    return None


def _is_shared_kernel_db_path(mod: str) -> bool:
    segs = [s for s in mod.split(".") if s]
    return len(segs) >= 4 and segs[:4] == ["app", "shared_kernel", "infrastructure", "db"]


def _path_is_repo_module(mod: str) -> bool:
    segs = [s for s in mod.split(".") if s]
    for idx, seg in enumerate(segs[:-1]):
        if seg == "infrastructure":
            for nxt in segs[idx + 1 :]:
                if nxt == "repository" or (nxt.endswith("_repository") and nxt != "_repository"):
                    return True
    return False


def _is_repository_module_import(entry: _ImportEntry) -> bool:
    resolved_segs = [s for s in entry.resolved_module.split(".") if s]
    # Wildcard import from ANY *.infrastructure* module
    if entry.is_from and entry.imported_name == "*":
        return "infrastructure" in resolved_segs

    combined = (
        f"{entry.resolved_module}.{entry.imported_name}"
        if (entry.is_from and entry.resolved_module)
        else (entry.imported_name if entry.is_from else entry.resolved_module)
    )
    combined_segs = [s for s in combined.split(".") if s]

    # Package-level infrastructure import (e.g. import app.x.infrastructure)
    if combined_segs and combined_segs[-1] == "infrastructure":
        return True
    if not entry.is_from and resolved_segs and resolved_segs[-1] == "infrastructure":
        return True

    # Any import from app.shared_kernel.infrastructure.db*
    if _is_shared_kernel_db_path(entry.resolved_module) or _is_shared_kernel_db_path(combined):
        return True

    # Direct repository module import (including nested *_repository)
    if _path_is_repo_module(entry.resolved_module) or _path_is_repo_module(combined):
        return True

    # Non-shared_kernel app.*.infrastructure import (blocks __init__.py re-exports)
    return (
        len(resolved_segs) >= 2
        and resolved_segs[0] == "app"
        and "infrastructure" in resolved_segs
        and resolved_segs[:3] != ["app", "shared_kernel", "infrastructure"]
    )


def _is_outer_layer_import(entry: _ImportEntry) -> bool:
    targets = [entry.resolved_module]
    if entry.is_from and entry.imported_name != "*":
        targets.append(
            f"{entry.resolved_module}.{entry.imported_name}"
            if entry.resolved_module
            else entry.imported_name
        )
    for target in targets:
        segs = [seg for seg in target.split(".") if seg]
        if segs and segs[0] == "app" and any(seg in OUTER_LAYER_SEGMENTS for seg in segs[1:]):
            return True
    return False


def _iter_decorated_nodes(
    tree: ast.AST,
) -> list[ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef]:
    return [
        node
        for node in ast.walk(tree)
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
    ]


def _check_basemodel_subclasses(
    tree: ast.AST,
    symbol_map: dict[str, set[str]],
    norm_rel: str,
    rule: str,
    role: str,
) -> list[Violation]:
    violations: list[Violation] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and any(
            _is_basemodel_ref(base, symbol_map) for base in node.bases
        ):
            violations.append(
                Violation(
                    file=norm_rel,
                    line=node.lineno,
                    rule=rule,
                    message=f"Pydantic BaseModel subclass '{node.name}' is forbidden in {role}",
                )
            )
    return violations


def _check_repository_classes(
    tree: ast.AST,
    norm_rel: str,
    rule: str,
    role: str,
) -> list[Violation]:
    violations: list[Violation] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name.endswith("Repository"):
            violations.append(
                Violation(
                    file=norm_rel,
                    line=node.lineno,
                    rule=rule,
                    message=f"Repository class '{node.name}' is forbidden in {role}",
                )
            )
    return violations


def _check_router_decorators(
    tree: ast.AST,
    router_vars: set[str],
    norm_rel: str,
    rule: str,
    role: str,
) -> list[Violation]:
    violations: list[Violation] = []
    for node in _iter_decorated_nodes(tree):
        for dec in node.decorator_list:
            if _is_router_decorator(dec, router_vars):
                violations.append(
                    Violation(
                        file=norm_rel,
                        line=dec.lineno,
                        rule=rule,
                        message=f"@router.* decorator is forbidden in {role}",
                    )
                )
    return violations


def _check_pydantic_imports(
    imports: list[_ImportEntry],
    norm_rel: str,
    rule: str,
    role: str,
) -> list[Violation]:
    violations: list[Violation] = []
    seen_lines: set[int] = set()
    for entry in imports:
        if entry.top_package == "pydantic" and entry.lineno not in seen_lines:
            seen_lines.add(entry.lineno)
            violations.append(
                Violation(
                    file=norm_rel,
                    line=entry.lineno,
                    rule=rule,
                    message=f"Pydantic import is forbidden in {role}",
                )
            )
    return violations


def _check_repository_imports(
    imports: list[_ImportEntry],
    norm_rel: str,
    rule: str,
    role: str,
) -> list[Violation]:
    violations: list[Violation] = []
    seen_lines: set[int] = set()
    for entry in imports:
        if _is_repository_module_import(entry) and entry.lineno not in seen_lines:
            seen_lines.add(entry.lineno)
            violations.append(
                Violation(
                    file=norm_rel,
                    line=entry.lineno,
                    rule=rule,
                    message=(
                        f"Direct repository/DB infrastructure import '{entry.resolved_module}' "
                        f"is forbidden in {role}"
                    ),
                )
            )
    return violations


def _check_admin_transaction_calls(
    tree: ast.AST,
    symbol_map: dict[str, set[str]],
    norm_rel: str,
) -> list[Violation]:
    violations: list[Violation] = []
    for call_node in ast.walk(tree):
        if isinstance(call_node, ast.Call):
            matched = _match_forbidden_db_call(
                call_node, symbol_map, frozenset({"admin_transaction"})
            )
            if matched is not None:
                violations.append(
                    Violation(
                        file=norm_rel,
                        line=call_node.lineno,
                        rule="ARCH604",
                        message=(
                            "Call to 'admin_transaction()' is forbidden outside "
                            "control-plane allowlist"
                        ),
                    )
                )
    return violations


def _check_owner_transaction_calls(
    tree: ast.AST,
    symbol_map: dict[str, set[str]],
    norm_rel: str,
) -> list[Violation]:
    violations: list[Violation] = []
    for call_node in ast.walk(tree):
        if isinstance(call_node, ast.Call):
            matched = _match_forbidden_db_call(call_node, symbol_map, OWNER_TX_CALLS)
            if matched is not None:
                violations.append(
                    Violation(
                        file=norm_rel,
                        line=call_node.lineno,
                        rule="ARCH604",
                        message=(f"Call to '{matched}()' is forbidden outside DB-owner allowlist"),
                    )
                )
    return violations


def _check_router_schema_bypasses(
    tree: ast.AST,
    symbol_map: dict[str, set[str]],
    norm_rel: str,
) -> list[Violation]:
    violations: list[Violation] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and any(
            _is_schema_module_ref(base, symbol_map) for base in node.bases
        ):
            violations.append(
                Violation(
                    file=norm_rel,
                    line=node.lineno,
                    rule="ARCH101",
                    message=(
                        f"Subclass '{node.name}' of presentation schema is forbidden in "
                        "presentation_router"
                    ),
                )
            )
        elif isinstance(node, ast.Call) and _is_create_model_call(node, symbol_map):
            violations.append(
                Violation(
                    file=norm_rel,
                    line=node.lineno,
                    rule="ARCH101",
                    message="Pydantic create_model() is forbidden in presentation_router",
                )
            )
    return violations


def _check_fastapi_imports(
    imports: list[_ImportEntry],
    norm_rel: str,
    rule: str,
    role: str,
) -> list[Violation]:
    violations: list[Violation] = []
    seen_lines: set[int] = set()
    for entry in imports:
        if entry.top_package == "fastapi" and entry.lineno not in seen_lines:
            seen_lines.add(entry.lineno)
            violations.append(
                Violation(
                    file=norm_rel,
                    line=entry.lineno,
                    rule=rule,
                    message=f"FastAPI import is forbidden in {role}",
                )
            )
    return violations


def _check_sqlalchemy_and_db_calls(
    tree: ast.AST,
    imports: list[_ImportEntry],
    symbol_map: dict[str, set[str]],
    norm_rel: str,
    rule: str,
    role: str,
    forbidden_calls: frozenset[str] = ALL_DB_SESSION_CALLS,
) -> list[Violation]:
    violations: list[Violation] = []
    seen_import_lines: set[int] = set()
    for entry in imports:
        if entry.top_package == "sqlalchemy" and entry.lineno not in seen_import_lines:
            seen_import_lines.add(entry.lineno)
            violations.append(
                Violation(
                    file=norm_rel,
                    line=entry.lineno,
                    rule=rule,
                    message=f"SQLAlchemy import is forbidden in {role}",
                )
            )
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            matched = _match_forbidden_db_call(node, symbol_map, forbidden_calls)
            if matched is not None:
                violations.append(
                    Violation(
                        file=norm_rel,
                        line=node.lineno,
                        rule=rule,
                        message=f"Call to '{matched}()' is forbidden in {role}",
                    )
                )
    return violations


def _check_validator_router_or_app_usage(
    tree: ast.AST,
    imports: list[_ImportEntry],
    symbol_map: dict[str, set[str]],
    router_vars: set[str],
    norm_rel: str,
) -> list[Violation]:
    violations: list[Violation] = []
    forbidden_fastapi_symbols = {"APIRouter", "FastAPI"}
    for entry in imports:
        if (
            entry.is_from
            and entry.top_package == "fastapi"
            and entry.imported_name in forbidden_fastapi_symbols
        ):
            violations.append(
                Violation(
                    file=norm_rel,
                    line=entry.lineno,
                    rule="ARCH301",
                    message=(
                        f"Importing '{entry.imported_name}' is forbidden in presentation_validators"
                    ),
                )
            )

    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            cands = _resolve_candidates(node.func, symbol_map)
            for sym in forbidden_fastapi_symbols:
                if any(c == sym or c.endswith(f".{sym}") for c in cands):
                    violations.append(
                        Violation(
                            file=norm_rel,
                            line=node.lineno,
                            rule="ARCH301",
                            message=f"Calling '{sym}()' is forbidden in presentation_validators",
                        )
                    )
                    break

    violations.extend(
        _check_router_decorators(tree, router_vars, norm_rel, "ARCH301", "presentation_validators")
    )
    return violations


def _extract_module_root(norm_rel: str) -> tuple[str, str] | None:
    parts = PurePosixPath(norm_rel).parts
    if len(parts) == 3 and parts[0] == "app" and parts[1] == "platform" and parts[2] == "wiring.py":
        return (parts[1], "__root__")
    if len(parts) >= 4 and parts[0] == "app" and parts[1] in MODULE_GROUPS:
        if parts[2] in MODULE_LAYER_DIRS:
            return (parts[1], "__root__")
        return (parts[1], parts[2])
    return None


def _import_full_targets(entry: _ImportEntry) -> list[str]:
    if entry.is_from:
        if entry.imported_name == "*":
            return [entry.resolved_module] if entry.resolved_module else []
        full = (
            f"{entry.resolved_module}.{entry.imported_name}"
            if entry.resolved_module
            else entry.imported_name
        )
        return [full]
    return [entry.resolved_module] if entry.resolved_module else []


def _check_shared_kernel_isolation(
    imports: list[_ImportEntry],
    norm_rel: str,
) -> list[Violation]:
    violations: list[Violation] = []
    seen_lines: set[int] = set()
    for entry in imports:
        for target in _import_full_targets(entry):
            segs = [s for s in target.split(".") if s]
            if (
                len(segs) >= 2
                and segs[0] == "app"
                and segs[1] in SHARED_KERNEL_FORBIDDEN_APPS
                and entry.lineno not in seen_lines
            ):
                seen_lines.add(entry.lineno)
                violations.append(
                    Violation(
                        file=norm_rel,
                        line=entry.lineno,
                        rule="ARCH902",
                        message=(
                            f"shared_kernel is forbidden from importing '{target}' "
                            "(use shared_kernel.domain.gateway_registry ports instead)"
                        ),
                    )
                )
    return violations


def _check_runtime_bootstrap_imports(
    imports: list[_ImportEntry],
    norm_rel: str,
) -> list[Violation]:
    violations: list[Violation] = []
    seen_lines: set[int] = set()
    for entry in imports:
        for target in _import_full_targets(entry):
            segs = [s for s in target.split(".") if s]
            if (
                len(segs) >= 2
                and segs[0] == "app"
                and segs[1] == "bootstrap"
                and entry.lineno not in seen_lines
            ):
                seen_lines.add(entry.lineno)
                violations.append(
                    Violation(
                        file=norm_rel,
                        line=entry.lineno,
                        rule="ARCH903",
                        message=f"Runtime module is forbidden from importing '{target}'",
                    )
                )
    return violations


def _check_module_boundary(
    imports: list[_ImportEntry],
    norm_rel: str,
) -> list[Violation]:
    own_mod = _extract_module_root(norm_rel)
    violations: list[Violation] = []
    seen_lines: set[int] = set()
    for entry in imports:
        for target in _import_full_targets(entry):
            segs = [s for s in target.split(".") if s]
            if not segs or segs[0] != "app":
                continue
            if len(segs) >= 2 and segs[1] in {"shared_kernel", "bootstrap"}:
                continue
            if own_mod is not None and len(segs) >= 3:
                if own_mod[1] == "__root__":
                    if segs[1] == own_mod[0] and (
                        segs[2] in MODULE_LAYER_DIRS or segs[2] == "wiring"
                    ):
                        continue
                elif (segs[1], segs[2]) == own_mod:
                    continue
            if (
                len(segs) >= 4
                and segs[1] in MODULE_GROUPS
                and segs[2] not in MODULE_LAYER_DIRS
                and segs[3] == "public"
            ):
                continue
            if entry.lineno not in seen_lines:
                seen_lines.add(entry.lineno)
                violations.append(
                    Violation(
                        file=norm_rel,
                        line=entry.lineno,
                        rule="ARCH901",
                        message=(
                            f"Cross-module internal import '{target}' is forbidden; "
                            "import only from another module's public.py gateway"
                        ),
                    )
                )
    return violations


def _check_direct_repo_module_imports(
    imports: list[_ImportEntry],
    norm_rel: str,
    rule: str,
    role: str,
) -> list[Violation]:
    violations: list[Violation] = []
    seen_lines: set[int] = set()
    for entry in imports:
        combined = (
            f"{entry.resolved_module}.{entry.imported_name}"
            if (entry.is_from and entry.resolved_module and entry.imported_name != "*")
            else (entry.imported_name if entry.is_from else entry.resolved_module)
        )
        if (
            _path_is_repo_module(entry.resolved_module) or _path_is_repo_module(combined)
        ) and entry.lineno not in seen_lines:
            seen_lines.add(entry.lineno)
            violations.append(
                Violation(
                    file=norm_rel,
                    line=entry.lineno,
                    rule=rule,
                    message=(
                        f"Direct repository import '{entry.resolved_module}' is forbidden in "
                        f"{role} (use module public.py gateways instead)"
                    ),
                )
            )
    return violations


def _is_exec_driver_sql_call(call: ast.Call, symbol_map: dict[str, set[str]]) -> bool:
    if isinstance(call.func, ast.Attribute) and call.func.attr == "exec_driver_sql":
        return True
    parts = _extract_dotted(call.func)
    if parts and parts[-1] == "exec_driver_sql":
        return True
    candidates = _resolve_candidates(call.func, symbol_map)
    return any(c == "exec_driver_sql" or c.endswith(".exec_driver_sql") for c in candidates)


def _check_no_raw_text(
    tree: ast.AST,
    imports: list[_ImportEntry],
    symbol_map: dict[str, set[str]],
    norm_rel: str,
    rule: str = "ARCH904",
    role: str = "ORM-migrated repository",
) -> list[Violation]:
    violations: list[Violation] = []
    seen_import_lines: set[int] = set()
    for entry in imports:
        is_text_import = (
            entry.is_from and entry.top_package == "sqlalchemy" and entry.imported_name == "text"
        )
        if is_text_import and entry.lineno not in seen_import_lines:
            seen_import_lines.add(entry.lineno)
            violations.append(
                Violation(
                    file=norm_rel,
                    line=entry.lineno,
                    rule=rule,
                    message=f"sqlalchemy.text import is forbidden in {role}",
                )
            )
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            matched = _match_forbidden_db_call(node, symbol_map, frozenset({"text"}))
            if matched is not None:
                violations.append(
                    Violation(
                        file=norm_rel,
                        line=node.lineno,
                        rule=rule,
                        message=f"Raw SQL text() call is forbidden in {role}",
                    )
                )
            elif _is_exec_driver_sql_call(node, symbol_map):
                violations.append(
                    Violation(
                        file=norm_rel,
                        line=node.lineno,
                        rule=rule,
                        message=f"Raw SQL exec_driver_sql() call is forbidden in {role}",
                    )
                )
    return violations


def _check_db_session_calls_only(
    tree: ast.AST,
    symbol_map: dict[str, set[str]],
    norm_rel: str,
    rule: str,
    role: str,
) -> list[Violation]:
    violations: list[Violation] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            matched = _match_forbidden_db_call(node, symbol_map, DB_SESSION_ONLY_CALLS)
            if matched is not None:
                violations.append(
                    Violation(
                        file=norm_rel,
                        line=node.lineno,
                        rule=rule,
                        message=f"Call to '{matched}()' is forbidden in {role}",
                    )
                )
    return violations


def _is_orm_models_module_import(entry: _ImportEntry) -> bool:
    for target in _import_full_targets(entry):
        segs = [s for s in target.split(".") if s]
        for seg in segs:
            if seg == "models" or (seg.endswith("_models") and seg != "_models"):
                return True
    return False


def _is_orm_base_ref(expr: ast.expr, symbol_map: dict[str, set[str]]) -> bool:
    candidates = _resolve_candidates(expr, symbol_map)
    return any(
        c in ORM_BASE_NAMES or any(c.endswith(f".{base}") for base in ORM_BASE_NAMES)
        for c in candidates
    )


def _matches_prefix(norm_rel: str, prefixes: tuple[str, ...]) -> bool:
    return any(norm_rel.startswith(prefix) for prefix in prefixes)


def _is_module_package_root(mod_segs: list[str]) -> bool:
    if len(mod_segs) == 2 and mod_segs[0] == "app" and mod_segs[1] in {"shared_kernel", "platform"}:
        return True
    return (
        len(mod_segs) == 3
        and mod_segs[0] == "app"
        and mod_segs[1] in MODULE_GROUPS
        and mod_segs[2] not in MODULE_LAYER_DIRS
    )


def _is_shared_kernel_db_session_or_engine(mod: str) -> bool:
    segs = [s for s in mod.split(".") if s]
    return (
        len(segs) >= 5
        and segs[:4] == ["app", "shared_kernel", "infrastructure", "db"]
        and segs[4] in {"session", "engine"}
    )


def _is_own_module_wiring_import(entry: _ImportEntry, norm_rel: str) -> bool:
    """Return True if *entry* is an allowlisted CLI importing `build_*` from its own wiring.py."""
    if norm_rel not in APPLICATION_CLI_WIRING_ALLOWLIST:
        return False
    own_mod = _extract_module_root(norm_rel)
    if own_mod is None or own_mod[1] == "__root__":
        return False
    expected_wiring = f"app.{own_mod[0]}.{own_mod[1]}.wiring"
    return (
        entry.is_from
        and entry.resolved_module == expected_wiring
        and entry.imported_name != "*"
        and entry.imported_name.startswith("build_")
    )


def _check_no_infrastructure_imports(
    imports: list[_ImportEntry],
    norm_rel: str,
    rule: str = "ARCH504",
    role: str = "application",
) -> list[Violation]:
    violations: list[Violation] = []
    seen_lines: set[int] = set()
    for entry in imports:
        if entry.lineno in seen_lines:
            continue
        mod_segs = [s for s in entry.resolved_module.split(".") if s]
        if not mod_segs or mod_segs[0] != "app":
            continue

        target_display = (
            f"{entry.resolved_module}.{entry.imported_name}"
            if (entry.is_from and entry.imported_name != "*")
            else entry.resolved_module
        )
        is_infra_mod = "infrastructure" in mod_segs[1:] or (
            entry.is_from
            and entry.imported_name == "infrastructure"
            and _is_module_package_root(mod_segs)
        )
        is_wiring_mod = "wiring" in mod_segs[1:] or (
            entry.is_from and entry.imported_name == "wiring" and _is_module_package_root(mod_segs)
        )

        if is_infra_mod:
            seen_lines.add(entry.lineno)
            violations.append(
                Violation(
                    file=norm_rel,
                    line=entry.lineno,
                    rule=rule,
                    message=(
                        f"Infrastructure import '{target_display}' is forbidden in {role} "
                        "(inject Domain Ports via wiring.py)"
                    ),
                )
            )
        elif is_wiring_mod:
            if _is_own_module_wiring_import(entry, norm_rel):
                continue
            seen_lines.add(entry.lineno)
            violations.append(
                Violation(
                    file=norm_rel,
                    line=entry.lineno,
                    rule=rule,
                    message=(
                        f"Composition-root wiring import '{target_display}' is forbidden in "
                        f"{role} (inject Domain Ports instead)"
                    ),
                )
            )
    return violations


def _check_module_wiring_rules(
    tree: ast.AST,
    imports: list[_ImportEntry],
    symbol_map: dict[str, set[str]],
    router_vars: set[str],
    norm_rel: str,
) -> list[Violation]:
    role = "module_wiring"
    violations: list[Violation] = []
    violations.extend(_check_fastapi_imports(imports, norm_rel, "ARCH802", role))
    violations.extend(_check_pydantic_imports(imports, norm_rel, "ARCH802", role))
    seen_settings_lines: set[int] = set()
    seen_db_import_lines: set[int] = set()
    for entry in imports:
        if entry.top_package == "pydantic_settings" and entry.lineno not in seen_settings_lines:
            seen_settings_lines.add(entry.lineno)
            violations.append(
                Violation(
                    file=norm_rel,
                    line=entry.lineno,
                    rule="ARCH802",
                    message=f"Pydantic settings import is forbidden in {role}",
                )
            )
        if (
            _is_shared_kernel_db_session_or_engine(entry.resolved_module)
            or any(
                _is_shared_kernel_db_session_or_engine(target)
                for target in _import_full_targets(entry)
            )
        ) and entry.lineno not in seen_db_import_lines:
            seen_db_import_lines.add(entry.lineno)
            violations.append(
                Violation(
                    file=norm_rel,
                    line=entry.lineno,
                    rule="ARCH802",
                    message=(
                        f"Database session/engine import '{entry.resolved_module}' is forbidden "
                        f"in {role}"
                    ),
                )
            )
    violations.extend(_check_basemodel_subclasses(tree, symbol_map, norm_rel, "ARCH802", role))
    violations.extend(_check_router_decorators(tree, router_vars, norm_rel, "ARCH802", role))
    violations.extend(
        _check_sqlalchemy_and_db_calls(tree, imports, symbol_map, norm_rel, "ARCH802", role)
    )
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _is_exec_driver_sql_call(node, symbol_map):
            violations.append(
                Violation(
                    file=norm_rel,
                    line=node.lineno,
                    rule="ARCH802",
                    message=f"Raw SQL exec_driver_sql() call is forbidden in {role}",
                )
            )
        elif isinstance(node, ast.ClassDef):
            violations.append(
                Violation(
                    file=norm_rel,
                    line=node.lineno,
                    rule="ARCH802",
                    message=(
                        f"Class definition '{node.name}' is forbidden in {role} "
                        "(wiring files must contain factory functions only; "
                        "adapters belong in infrastructure/)"
                    ),
                )
            )
    return violations


def _check_public_gateway_rules(
    tree: ast.AST,
    imports: list[_ImportEntry],
    symbol_map: dict[str, set[str]],
    router_vars: set[str],
    norm_rel: str,
    *,
    strict_no_sqlalchemy: bool = False,
) -> list[Violation]:
    role = "module_public_gateway"
    violations: list[Violation] = []
    violations.extend(_check_fastapi_imports(imports, norm_rel, "ARCH905", role))
    violations.extend(_check_pydantic_imports(imports, norm_rel, "ARCH905", role))
    violations.extend(_check_basemodel_subclasses(tree, symbol_map, norm_rel, "ARCH905", role))
    violations.extend(_check_router_decorators(tree, router_vars, norm_rel, "ARCH905", role))
    if strict_no_sqlalchemy:
        violations.extend(
            _check_sqlalchemy_and_db_calls(tree, imports, symbol_map, norm_rel, "ARCH905", role)
        )
        seen_db_lines: set[int] = set()
        for entry in imports:
            if (
                _is_shared_kernel_db_path(entry.resolved_module)
                or any(_is_shared_kernel_db_path(target) for target in _import_full_targets(entry))
            ) and entry.lineno not in seen_db_lines:
                seen_db_lines.add(entry.lineno)
                violations.append(
                    Violation(
                        file=norm_rel,
                        line=entry.lineno,
                        rule="ARCH905",
                        message=(
                            f"Database infrastructure import '{entry.resolved_module}' is "
                            f"forbidden in {role}"
                        ),
                    )
                )
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and _is_exec_driver_sql_call(node, symbol_map):
                violations.append(
                    Violation(
                        file=norm_rel,
                        line=node.lineno,
                        rule="ARCH905",
                        message=f"Raw SQL exec_driver_sql() call is forbidden in {role}",
                    )
                )
    else:
        violations.extend(_check_no_raw_text(tree, imports, symbol_map, norm_rel, "ARCH905", role))

    seen_model_lines: set[int] = set()
    for entry in imports:
        if _is_orm_models_module_import(entry) and entry.lineno not in seen_model_lines:
            seen_model_lines.add(entry.lineno)
            violations.append(
                Violation(
                    file=norm_rel,
                    line=entry.lineno,
                    rule="ARCH905",
                    message=(
                        "ORM models import is forbidden in module_public_gateway "
                        "(gateways must return pure dicts/DTOs via repository/service)"
                    ),
                )
            )
        elif (
            (entry.is_from and entry.imported_name in ORM_BASE_NAMES)
            or any(
                target.rsplit(".", 1)[-1] in ORM_BASE_NAMES
                for target in _import_full_targets(entry)
            )
        ) and entry.lineno not in seen_model_lines:
            seen_model_lines.add(entry.lineno)
            violations.append(
                Violation(
                    file=norm_rel,
                    line=entry.lineno,
                    rule="ARCH905",
                    message=(
                        "ORM base class import is forbidden in module_public_gateway "
                        "(gateways must not expose SQLAlchemy ORM models)"
                    ),
                )
            )

    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and any(
            _is_orm_base_ref(base, symbol_map) for base in node.bases
        ):
            violations.append(
                Violation(
                    file=norm_rel,
                    line=node.lineno,
                    rule="ARCH905",
                    message=(
                        f"ORM model class '{node.name}' is forbidden in module_public_gateway"
                    ),
                )
            )

    return violations


def scan_file(
    path: Path,
    rel_path: str,
    *,
    strict_clean_app_prefixes: tuple[str, ...] | None = None,
    strict_public_no_sqlalchemy_prefixes: tuple[str, ...] | None = None,
) -> list[Violation]:
    """Scan a single Python file against its classified architectural role."""
    norm_rel = _normalize_rel_path(rel_path)
    if PurePosixPath(norm_rel).name == "__init__.py":
        return []

    active_clean_app_prefixes = (
        STRICT_CLEAN_APP_PREFIXES
        if strict_clean_app_prefixes is None
        else strict_clean_app_prefixes
    )
    active_public_no_sqla_prefixes = (
        STRICT_PUBLIC_NO_SQLALCHEMY_PREFIXES
        if strict_public_no_sqlalchemy_prefixes is None
        else strict_public_no_sqlalchemy_prefixes
    )

    role = classify_file(norm_rel)
    if role is None:
        return [
            Violation(
                file=norm_rel,
                line=1,
                rule="ARCH001",
                message=f"Unclassified file under app/: '{norm_rel}'",
            )
        ]

    source = path.read_text(encoding="utf-8")
    violations: list[Violation] = []

    max_lines = MAX_LINES_BY_ROLE.get(role)
    if max_lines is not None:
        line_count = len(source.splitlines())
        if line_count > max_lines:
            violations.append(
                Violation(
                    file=norm_rel,
                    line=max_lines + 1,
                    rule="ARCH002",
                    message=f"File has {line_count} lines, exceeding max {max_lines} for '{role}'",
                )
            )

    try:
        tree = ast.parse(source, filename=norm_rel)
    except SyntaxError as exc:
        violations.append(
            Violation(
                file=norm_rel,
                line=exc.lineno or 1,
                rule="ARCH000",
                message=f"Syntax error: {exc.msg}",
            )
        )
        return violations

    imports, symbol_map, router_vars = _collect_imports_and_symbols(tree, norm_rel)

    if role in {"entrypoint", "bootstrap"}:
        violations.extend(_check_router_decorators(tree, router_vars, norm_rel, "ARCH801", role))
        violations.extend(_check_basemodel_subclasses(tree, symbol_map, norm_rel, "ARCH801", role))
        violations.extend(_check_direct_repo_module_imports(imports, norm_rel, "ARCH801", role))
        if norm_rel not in BOOTSTRAP_DB_ALLOWLIST:
            violations.extend(
                _check_sqlalchemy_and_db_calls(tree, imports, symbol_map, norm_rel, "ARCH801", role)
            )

    elif role == "presentation_router":
        violations.extend(_check_basemodel_subclasses(tree, symbol_map, norm_rel, "ARCH101", role))
        violations.extend(_check_router_schema_bypasses(tree, symbol_map, norm_rel))
        for node in _iter_decorated_nodes(tree):
            for dec in node.decorator_list:
                if _is_pydantic_validator_decorator(dec, symbol_map):
                    violations.append(
                        Violation(
                            file=norm_rel,
                            line=dec.lineno,
                            rule="ARCH102",
                            message=(
                                "Pydantic @field_validator/@model_validator decorator is "
                                "forbidden in presentation_router"
                            ),
                        )
                    )
        violations.extend(
            _check_sqlalchemy_and_db_calls(tree, imports, symbol_map, norm_rel, "ARCH103", role)
        )
        violations.extend(_check_repository_classes(tree, norm_rel, "ARCH104", role))
        violations.extend(_check_repository_imports(imports, norm_rel, "ARCH105", role))

    elif role == "presentation_schemas":
        violations.extend(_check_fastapi_imports(imports, norm_rel, "ARCH201", role))
        violations.extend(_check_router_decorators(tree, router_vars, norm_rel, "ARCH202", role))
        violations.extend(
            _check_sqlalchemy_and_db_calls(tree, imports, symbol_map, norm_rel, "ARCH203", role)
        )
        violations.extend(_check_repository_classes(tree, norm_rel, "ARCH203", role))
        violations.extend(_check_repository_imports(imports, norm_rel, "ARCH203", role))

    elif role == "presentation_validators":
        violations.extend(
            _check_validator_router_or_app_usage(tree, imports, symbol_map, router_vars, norm_rel)
        )
        violations.extend(_check_basemodel_subclasses(tree, symbol_map, norm_rel, "ARCH302", role))
        violations.extend(
            _check_sqlalchemy_and_db_calls(tree, imports, symbol_map, norm_rel, "ARCH303", role)
        )
        violations.extend(_check_repository_classes(tree, norm_rel, "ARCH303", role))
        violations.extend(_check_repository_imports(imports, norm_rel, "ARCH303", role))

    elif role == "presentation_dependencies":
        violations.extend(
            _check_sqlalchemy_and_db_calls(tree, imports, symbol_map, norm_rel, "ARCH401", role)
        )
        violations.extend(_check_basemodel_subclasses(tree, symbol_map, norm_rel, "ARCH401", role))

    elif role == "presentation_exception_handlers":
        violations.extend(
            _check_sqlalchemy_and_db_calls(tree, imports, symbol_map, norm_rel, "ARCH402", role)
        )
        violations.extend(_check_basemodel_subclasses(tree, symbol_map, norm_rel, "ARCH402", role))

    elif role == "application":
        violations.extend(_check_fastapi_imports(imports, norm_rel, "ARCH501", role))
        violations.extend(_check_router_decorators(tree, router_vars, norm_rel, "ARCH501", role))
        violations.extend(_check_pydantic_imports(imports, norm_rel, "ARCH502", role))
        violations.extend(_check_basemodel_subclasses(tree, symbol_map, norm_rel, "ARCH502", role))
        violations.extend(
            _check_sqlalchemy_and_db_calls(tree, imports, symbol_map, norm_rel, "ARCH503", role)
        )
        if _matches_prefix(norm_rel, active_clean_app_prefixes):
            violations.extend(_check_no_infrastructure_imports(imports, norm_rel, "ARCH504", role))

    elif role == "module_wiring":
        violations.extend(
            _check_module_wiring_rules(tree, imports, symbol_map, router_vars, norm_rel)
        )

    elif role == "infrastructure_repository":
        violations.extend(_check_fastapi_imports(imports, norm_rel, "ARCH601", role))
        violations.extend(_check_pydantic_imports(imports, norm_rel, "ARCH602", role))
        violations.extend(_check_basemodel_subclasses(tree, symbol_map, norm_rel, "ARCH602", role))
        violations.extend(_check_router_decorators(tree, router_vars, norm_rel, "ARCH603", role))
        if norm_rel not in CONTROL_PLANE_ADMIN_TX_ALLOWLIST:
            violations.extend(_check_admin_transaction_calls(tree, symbol_map, norm_rel))
        if norm_rel not in OWNER_TX_REPO_ALLOWLIST:
            violations.extend(_check_owner_transaction_calls(tree, symbol_map, norm_rel))

    elif role == "infrastructure_models":
        violations.extend(_check_fastapi_imports(imports, norm_rel, "ARCH601", role))
        violations.extend(_check_pydantic_imports(imports, norm_rel, "ARCH602", role))
        violations.extend(_check_basemodel_subclasses(tree, symbol_map, norm_rel, "ARCH602", role))
        violations.extend(_check_router_decorators(tree, router_vars, norm_rel, "ARCH603", role))
        violations.extend(_check_no_raw_text(tree, imports, symbol_map, norm_rel, "ARCH904", role))
        violations.extend(_check_db_session_calls_only(tree, symbol_map, norm_rel, "ARCH604", role))

    elif role == "module_public_gateway":
        violations.extend(
            _check_public_gateway_rules(
                tree,
                imports,
                symbol_map,
                router_vars,
                norm_rel,
                strict_no_sqlalchemy=_matches_prefix(norm_rel, active_public_no_sqla_prefixes),
            )
        )

    elif role == "shared_infrastructure":
        violations.extend(_check_fastapi_imports(imports, norm_rel, "ARCH605", role))
        violations.extend(_check_basemodel_subclasses(tree, symbol_map, norm_rel, "ARCH605", role))
        violations.extend(_check_router_decorators(tree, router_vars, norm_rel, "ARCH605", role))
        if not norm_rel.startswith(SHARED_INFRA_ADMIN_TX_ALLOWLIST_PREFIX):
            violations.extend(_check_admin_transaction_calls(tree, symbol_map, norm_rel))
            violations.extend(_check_owner_transaction_calls(tree, symbol_map, norm_rel))

    elif role == "domain":
        seen_framework_lines: set[int] = set()
        seen_layer_lines: set[int] = set()
        for entry in imports:
            if (
                entry.top_package in {"fastapi", "sqlalchemy", "pydantic", "pydantic_settings"}
                and entry.lineno not in seen_framework_lines
            ):
                seen_framework_lines.add(entry.lineno)
                violations.append(
                    Violation(
                        file=norm_rel,
                        line=entry.lineno,
                        rule="ARCH701",
                        message=f"Framework import '{entry.top_package}' is forbidden in domain",
                    )
                )
            if _is_outer_layer_import(entry) and entry.lineno not in seen_layer_lines:
                seen_layer_lines.add(entry.lineno)
                violations.append(
                    Violation(
                        file=norm_rel,
                        line=entry.lineno,
                        rule="ARCH702",
                        message=(
                            f"Outer-layer import '{entry.resolved_module}' is forbidden in domain"
                        ),
                    )
                )

    # Cross-cutting Modular Monolith & ORM isolation rules (ARCH901-ARCH904 — 100% repo-wide)
    if norm_rel.startswith("app/shared_kernel/"):
        violations.extend(_check_shared_kernel_isolation(imports, norm_rel))

    parts = PurePosixPath(norm_rel).parts
    if len(parts) >= 2 and parts[0] == "app" and parts[1] in RUNTIME_APP_GROUPS:
        violations.extend(_check_runtime_bootstrap_imports(imports, norm_rel))

    if len(parts) >= 2 and parts[0] == "app" and parts[1] in MODULE_GROUPS:
        violations.extend(_check_module_boundary(imports, norm_rel))

    if norm_rel not in RAW_SQL_PLUMBING_ALLOWLIST and (
        norm_rel in NO_RAW_TEXT_FILES or role == "infrastructure_repository"
    ):
        violations.extend(_check_no_raw_text(tree, imports, symbol_map, norm_rel, "ARCH904", role))

    violations.sort(key=lambda v: (v.file, v.line, v.rule, v.message))
    return violations


def collect_files(root: Path, scopes: list[str] | None = None) -> list[tuple[Path, str]]:
    """Collect non-__init__.py Python files under app/ (or specified relative scopes)."""
    root_resolved = root.resolve()
    targets: list[Path] = []
    if scopes:
        for scope in scopes:
            norm_scope = _normalize_rel_path(scope).rstrip("/")
            target = root_resolved / norm_scope
            if not target.exists():
                raise FileNotFoundError(f"Scope path does not exist: '{scope}' ({target})")
            targets.append(target)
    else:
        targets.append(root_resolved / "app")

    collected: dict[str, Path] = {}
    for target in targets:
        if not target.exists():
            continue
        candidates = [target] if target.is_file() else list(target.rglob("*.py"))
        for file_path in candidates:
            if file_path.suffix != ".py":
                continue
            if "__pycache__" in file_path.parts:
                continue
            if file_path.name == "__init__.py":
                continue
            rel = file_path.resolve().relative_to(root_resolved).as_posix()
            collected[rel] = file_path

    return [(collected[rel], rel) for rel in sorted(collected)]


def scan_tree(root: Path, scopes: list[str] | None = None) -> list[Violation]:
    """Scan all eligible files under root (or specified scopes) and return sorted violations."""
    violations: list[Violation] = []
    for file_path, rel_path in collect_files(root, scopes):
        violations.extend(scan_file(file_path, rel_path))
    violations.sort(key=lambda v: (v.file, v.line, v.rule, v.message))
    return violations


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Enforce strict DDD layer separation and file-role rules across app/."
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=Path(__file__).resolve().parent.parent,
        help="Repository root containing app/ (default: repository root).",
    )
    parser.add_argument(
        "--scope",
        action="append",
        default=None,
        help="Relative path scope under --root to scan (repeatable).",
    )
    args = parser.parse_args(argv)

    try:
        files = collect_files(args.root, args.scope)
    except FileNotFoundError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    violations: list[Violation] = []
    for file_path, rel_path in files:
        violations.extend(scan_file(file_path, rel_path))
    violations.sort(key=lambda v: (v.file, v.line, v.rule, v.message))

    for v in violations:
        print(f"{v.file}:{v.line} [{v.rule}] {v.message}")
    print(f"Scanned {len(files)} file(s), found {len(violations)} violation(s).")
    return 0 if not violations else 1


if __name__ == "__main__":
    sys.exit(main())
