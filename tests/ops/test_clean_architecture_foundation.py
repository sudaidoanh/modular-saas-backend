from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from scripts.check_architecture import (
    MAX_LINES_BY_ROLE,
    Violation,
    classify_file,
    scan_file,
)
from sqlalchemy import Connection, create_engine

from app.shared_kernel import wiring as shared_wiring
from app.shared_kernel.domain.constants import Role
from app.shared_kernel.domain.exceptions import ValidationError
from app.shared_kernel.domain.ports import (
    AppSettingsPort,
    CacheServicePort,
    CloudServicesPort,
    MailPort,
    MigrationRunnerPort,
    NotificationHubPort,
    ObjectStoragePort,
    OutboxQueueMetricsPort,
    PaymentGatewayPort,
    PrincipalRepositoryPort,
    QueuePort,
    RateLimiterPort,
    RequestContextPort,
    SecretProviderPort,
    TokenServicePort,
    TransactionHandle,
)
from app.shared_kernel.domain.rules import (
    MAX_LOGO_BYTES,
    REQUEST_ID_HEADER,
    SAFE_REQUEST_ID_RE,
    sanitize_csv_cell,
    sanitize_log_value,
    validate_logo_upload,
    validate_safe_url,
)
from app.shared_kernel.domain.value_objects import AuthPrincipal, MembershipClaim
from app.shared_kernel.infrastructure.db.session import narrow_connection
from app.shared_kernel.infrastructure.observability import request_context
from app.shared_kernel.infrastructure.security import sanitizers

REPO_ROOT = Path(__file__).resolve().parents[2]


def _write(root: Path, rel_path: str, content: str) -> Path:
    file_path = root / rel_path
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_text(content, encoding="utf-8")
    return file_path


def _rules(violations: list[Violation]) -> set[str]:
    return {v.rule for v in violations}


def test_shared_kernel_wiring_returns_concrete_protocol_implementations() -> None:
    hub = shared_wiring.get_notification_hub_port()
    req_ctx = shared_wiring.get_request_context_port()
    cache = shared_wiring.get_cache_service_port()
    limiter = shared_wiring.get_rate_limiter_port()
    tokens = shared_wiring.get_token_service_port()
    cloud = shared_wiring.get_cloud_services_port()
    mail = shared_wiring.get_mail_port()
    payment = shared_wiring.get_payment_gateway_port()
    migrations = shared_wiring.get_migration_runner_port()
    outbox_metrics = shared_wiring.get_outbox_queue_metrics_port()
    principal_repo = shared_wiring.get_principal_repository_port()
    settings = shared_wiring.get_app_settings_port()

    assert isinstance(hub, NotificationHubPort)
    assert isinstance(req_ctx, RequestContextPort)
    assert isinstance(cache, CacheServicePort)
    assert isinstance(limiter, RateLimiterPort)
    assert isinstance(tokens, TokenServicePort)
    assert isinstance(cloud, CloudServicesPort)
    assert isinstance(cloud.storage, ObjectStoragePort)
    assert isinstance(cloud.queue, QueuePort)
    assert isinstance(cloud.secrets, SecretProviderPort)
    assert isinstance(mail, MailPort)
    assert isinstance(payment, PaymentGatewayPort)
    assert isinstance(migrations, MigrationRunnerPort)
    assert isinstance(outbox_metrics, OutboxQueueMetricsPort)
    assert isinstance(principal_repo, PrincipalRepositoryPort)
    assert isinstance(settings, AppSettingsPort)

    # Functional round-trips on pure local adapters
    with req_ctx.bind_request_context(
        request_id="wave1-req-001",
        company_slug="Demo-Co",
        actor_email="Owner@Demo.Local",
    ) as bound_id:
        assert bound_id == "wave1-req-001"
        assert req_ctx.get_request_id() == "wave1-req-001"
        assert req_ctx.get_company_slug() == "demo-co"
        assert req_ctx.get_actor_email() == "owner@demo.local"

    principal = AuthPrincipal(
        user_id=uuid4(),
        email="owner@demo.local",
        full_name="Demo Owner",
        is_platform_admin=False,
        memberships={"demo-co": MembershipClaim(role=Role.COMPANY_OWNER)},
    )
    access_token = tokens.create_access_token(principal)
    decoded = tokens.decode_access_token(access_token)
    assert decoded.user_id == principal.user_id
    assert decoded.email == principal.email

    portal_token = tokens.create_customer_portal_token("demo-co", "buyer@demo.local")
    assert tokens.decode_customer_portal_token(portal_token) == ("demo-co", "buyer@demo.local")

    sig = payment.sign_webhook_payload(b'{"event":"paid"}')
    assert payment.verify_webhook_signature(b'{"event":"paid"}', sig) is True
    assert payment.verify_webhook_signature(b'{"event":"tampered"}', sig) is False

    # Explicit __all__ exposes only get_*_port factory functions
    assert shared_wiring.__all__
    assert all(name.startswith("get_") and name.endswith("_port") for name in shared_wiring.__all__)
    assert "notification_hub" not in shared_wiring.__all__
    assert "cache_service" not in shared_wiring.__all__


def test_transaction_handle_structural_compatibility_and_narrow_connection() -> None:
    fake_handle: Any = SimpleNamespace(info={"pending_cache_invalidations": []})

    # TransactionHandle is intentionally NOT @runtime_checkable so adapters narrow fail-closed.
    tx_protocol: Any = TransactionHandle
    with pytest.raises(TypeError):
        isinstance(fake_handle, tx_protocol)

    assert narrow_connection(None) is None
    with pytest.raises(TypeError, match="Expected SQLAlchemy Connection"):
        narrow_connection(fake_handle)

    engine = create_engine("sqlite:///:memory:")
    try:
        with engine.connect() as real_conn:
            handle: TransactionHandle = real_conn
            assert narrow_connection(handle) is real_conn
    finally:
        engine.dispose()

    def _accept_conn(conn: Connection) -> TransactionHandle:
        return conn

    assert callable(_accept_conn)


def test_pure_domain_sanitizers_and_backwards_compatible_reexports() -> None:
    assert REQUEST_ID_HEADER == "X-Request-ID"
    assert SAFE_REQUEST_ID_RE.match("req_123-abc.01")
    assert SAFE_REQUEST_ID_RE.match("bad;drop table") is None
    assert SAFE_REQUEST_ID_RE.match("a" * 65) is None

    assert sanitize_csv_cell("=CMD|' /C calc'!A0") == "'=CMD|' /C calc'!A0"
    assert sanitize_csv_cell("  +1+1") == "'  +1+1"
    assert sanitize_csv_cell("normal-value") == "normal-value"
    assert sanitize_csv_cell(None) == ""

    assert sanitize_log_value("line1\r\nline2\x00") == "line1line2"
    assert validate_safe_url("https://example.com/logo.png", "logo_url") == (
        "https://example.com/logo.png"
    )
    assert validate_safe_url("/assets/logo.png", "logo_url") == "/assets/logo.png"
    with pytest.raises(ValidationError):
        validate_safe_url("javascript:alert(1)", "logo_url")

    png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
    assert validate_logo_upload(png_bytes, "logo.png", "image/png") == ("png", "image/png")
    with pytest.raises(ValidationError):
        validate_logo_upload(b"<svg><script>alert(1)</script></svg>", "bad.svg", "image/svg+xml")

    # Backwards-compatible re-exports from infrastructure modules
    assert sanitizers.MAX_LOGO_BYTES == MAX_LOGO_BYTES
    assert sanitizers.sanitize_csv_cell is sanitize_csv_cell
    assert sanitizers.sanitize_log_value is sanitize_log_value
    assert sanitizers.validate_safe_url is validate_safe_url
    assert sanitizers.validate_logo_upload is validate_logo_upload
    assert request_context.REQUEST_ID_HEADER == REQUEST_ID_HEADER
    assert request_context.SAFE_REQUEST_ID_RE is SAFE_REQUEST_ID_RE


@pytest.mark.parametrize(
    "rel_path",
    [
        "app/shared_kernel/domain/ports.py",
        "app/shared_kernel/domain/rules.py",
    ],
)
def test_shared_kernel_domain_files_have_zero_framework_or_outer_layer_imports(
    rel_path: str,
) -> None:
    file_path = REPO_ROOT / rel_path
    assert scan_file(file_path, rel_path) == []

    tree = ast.parse(file_path.read_text(encoding="utf-8"), filename=rel_path)
    forbidden_pkgs = {"fastapi", "sqlalchemy", "pydantic", "pydantic_settings"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".", 1)[0]
                assert top not in forbidden_pkgs
                assert "infrastructure" not in alias.name.split(".")
        elif isinstance(node, ast.ImportFrom) and node.module:
            top = node.module.split(".", 1)[0]
            assert top not in forbidden_pkgs
            assert "infrastructure" not in node.module.split(".")


@pytest.mark.parametrize(
    ("rel_path", "expected_role"),
    [
        ("app/shared_kernel/wiring.py", "module_wiring"),
        ("app/platform/wiring.py", "module_wiring"),
        ("app/modules/commerce/wiring.py", "module_wiring"),
        ("app/organization/audit/wiring.py", "module_wiring"),
        ("app/platform/billing/wiring.py", "module_wiring"),
    ],
)
def test_classify_file_module_wiring_valid_paths(rel_path: str, expected_role: str) -> None:
    assert classify_file(rel_path) == expected_role


@pytest.mark.parametrize(
    "rel_path",
    [
        "app/modules/wiring.py",
        "app/organization/wiring.py",
        "app/platform/application/wiring.py",
        "app/modules/commerce/application/wiring.py",
    ],
)
def test_classify_file_module_wiring_invalid_paths_return_none(rel_path: str) -> None:
    assert classify_file(rel_path) is None


def test_arch802_module_wiring_rejects_frameworks_classes_db_calls_and_line_limit(
    tmp_path: Path,
) -> None:
    rel = "app/modules/commerce/wiring.py"
    assert MAX_LINES_BY_ROLE["module_wiring"] == 80

    # Clean factory-only wiring passes
    clean = _write(
        tmp_path,
        rel,
        (
            "from __future__ import annotations\n"
            "from app.modules.commerce.application.service import CommerceService\n"
            "from app.modules.commerce.infrastructure.order_repository import (\n"
            "    SqlAlchemyOrderRepository,\n"
            ")\n"
            "from app.modules.inventory import public as inventory_public\n"
            "from app.shared_kernel.wiring import get_notification_hub_port\n\n"
            "def build_commerce_service() -> CommerceService:\n"
            "    _ = inventory_public\n"
            "    _ = get_notification_hub_port()\n"
            "    return CommerceService(SqlAlchemyOrderRepository())\n"
        ),
    )
    assert scan_file(clean, rel) == []

    # Max 80 lines enforced by ARCH002
    ok_80 = _write(tmp_path, rel, "x = 1\n" * 80)
    assert "ARCH002" not in _rules(scan_file(ok_80, rel))
    over_80 = _write(tmp_path, rel, "x = 1\n" * 81)
    assert "ARCH002" in _rules(scan_file(over_80, rel))

    # Forbidden constructs in module_wiring -> ARCH802
    forbidden_snippets = [
        "from fastapi import Depends\n",
        "from pydantic import BaseModel\n",
        "from pydantic_settings import BaseSettings\n",
        "import sqlalchemy\n",
        "from sqlalchemy import text\n",
        "from app.shared_kernel.infrastructure.db.session import company_session\n",
        "from app.shared_kernel.infrastructure.db.session import owner_advisory_lock\n",
        "from app.shared_kernel.infrastructure.db.engine import get_app_engine\n",
        "from app.shared_kernel.infrastructure.db import session\n",
        "from app.shared_kernel.infrastructure.db import engine\n",
        "def f() -> None:\n    text('SELECT 1')\n",
        "def f(conn: object) -> None:\n    conn.exec_driver_sql('SELECT 1')\n",
        "def f(ctx: object) -> None:\n    company_session(ctx)\n",
        "def f() -> None:\n    control_session()\n",
        "def f() -> None:\n    admin_transaction()\n",
        "def f() -> None:\n    owner_transaction()\n",
        "class InlineAdapter:\n    pass\n",
        (
            "router = object()\n"
            "@router.get('/orders')\n"
            "def list_orders() -> list[str]:\n"
            "    return []\n"
        ),
    ]
    for snippet in forbidden_snippets:
        bad = _write(tmp_path, rel, snippet)
        assert "ARCH802" in _rules(scan_file(bad, rel)), f"Expected ARCH802 for:\n{snippet}"


def test_module_wiring_respects_arch901_arch902_and_arch903(tmp_path: Path) -> None:
    # Cross-module internal import in module wiring -> ARCH901
    mod_rel = "app/modules/commerce/wiring.py"
    cross_mod = _write(
        tmp_path,
        mod_rel,
        "from app.modules.inventory.infrastructure.repository import SqlAlchemyInventoryRepo\n",
    )
    assert "ARCH901" in _rules(scan_file(cross_mod, mod_rel))

    # Bootstrap import in module wiring -> ARCH903
    boot_mod = _write(
        tmp_path,
        mod_rel,
        "from app.bootstrap.app_factory import create_app\n",
    )
    assert "ARCH903" in _rules(scan_file(boot_mod, mod_rel))

    # app/platform/wiring.py can import platform's own layers & sub-module public.py, not internals
    plat_rel = "app/platform/wiring.py"
    plat_ok = _write(
        tmp_path,
        plat_rel,
        (
            "from app.platform.application.service import PlatformService\n"
            "from app.platform.companies import public as companies_public\n"
            "from app.shared_kernel.wiring import get_notification_hub_port\n"
        ),
    )
    assert scan_file(plat_ok, plat_rel) == []

    plat_bad = _write(
        tmp_path,
        plat_rel,
        "from app.platform.companies.infrastructure.repository import SqlAlchemyCompanyRepo\n",
    )
    assert "ARCH901" in _rules(scan_file(plat_bad, plat_rel))

    # app/platform/presentation/router.py may import app.platform.wiring
    plat_router_rel = "app/platform/presentation/router.py"
    plat_router = _write(
        tmp_path,
        plat_router_rel,
        "from app.platform.wiring import build_platform_service\n",
    )
    assert "ARCH901" not in _rules(scan_file(plat_router, plat_router_rel))

    # app/shared_kernel/wiring.py cannot import modules or bootstrap -> ARCH902 / ARCH903
    sk_rel = "app/shared_kernel/wiring.py"
    sk_mod = _write(tmp_path, sk_rel, "from app.modules.commerce import public\n")
    assert "ARCH902" in _rules(scan_file(sk_mod, sk_rel))

    sk_boot = _write(tmp_path, sk_rel, "from app.bootstrap.seed import seed_all\n")
    sk_boot_rules = _rules(scan_file(sk_boot, sk_rel))
    assert "ARCH902" in sk_boot_rules
    assert "ARCH903" in sk_boot_rules


def test_arch504_application_forbids_infrastructure_and_wiring_when_opted_in(
    tmp_path: Path,
) -> None:
    rel = "app/modules/commerce/application/service.py"
    strict_prefixes = ("app/modules/",)

    clean = _write(
        tmp_path,
        rel,
        (
            "from __future__ import annotations\n"
            "from app.modules.commerce.domain.ports import OrderRepositoryPort\n"
            "from app.modules.commerce.domain.rules import wiring\n"
            "from app.modules.inventory import public as inventory_public\n"
            "from app.shared_kernel.domain.ports import CacheServicePort\n"
            "from app.shared_kernel.domain.rules import sanitize_csv_cell\n"
            "_ = wiring\n"
        ),
    )
    assert scan_file(clean, rel, strict_clean_app_prefixes=strict_prefixes) == []

    forbidden_snippets = [
        "from app.modules.commerce.infrastructure.repository import SqlAlchemyOrderRepo\n",
        "from app.shared_kernel.infrastructure.config import get_settings\n",
        "from app.shared_kernel.infrastructure.realtime.ws_hub import notification_hub\n",
        "import app.shared_kernel.infrastructure.cache.cache_service\n",
        "from ..infrastructure.repository import SqlAlchemyOrderRepo\n",
        "from .. import infrastructure\n",
        "from .. import wiring\n",
        "from ..wiring import build_commerce_service\n",
        "from app.shared_kernel.infrastructure.security.sanitizers import *\n",
        "from app.modules.commerce.wiring import build_commerce_service\n",
    ]
    for snippet in forbidden_snippets:
        bad = _write(tmp_path, rel, snippet)
        assert "ARCH504" in _rules(
            scan_file(bad, rel, strict_clean_app_prefixes=strict_prefixes)
        ), f"Expected ARCH504 for:\n{snippet}"
        # Not enforced when prefix does not match (staged Waves 1-3 rollout)
        assert "ARCH504" not in _rules(
            scan_file(bad, rel, strict_clean_app_prefixes=("app/platform/",))
        )


def test_arch504_cli_allows_own_wiring_only_and_forbids_infra(tmp_path: Path) -> None:
    from scripts.check_architecture import APPLICATION_CLI_WIRING_ALLOWLIST

    assert (
        frozenset(
            {
                "app/organization/audit/application/outbox_worker_cli.py",
                "app/platform/billing/application/monthly_close_cli.py",
                "app/platform/billing/application/anniversary_billing_cli.py",
                "app/platform/billing/application/retention_worker_cli.py",
            }
        )
        == APPLICATION_CLI_WIRING_ALLOWLIST
    )

    cli_rel = "app/organization/audit/application/outbox_worker_cli.py"
    strict_prefixes = ("app/organization/",)

    own_wiring = _write(
        tmp_path,
        cli_rel,
        (
            "from __future__ import annotations\n"
            "from app.organization.audit.wiring import build_outbox_relay_service\n"
            "_ = build_outbox_relay_service\n"
        ),
    )
    assert scan_file(own_wiring, cli_rel, strict_clean_app_prefixes=strict_prefixes) == []

    # Relative own wiring `build_*` import is also allowed in an allowlisted CLI
    rel_wiring = _write(
        tmp_path,
        cli_rel,
        "from ..wiring import build_outbox_relay_service\n",
    )
    assert scan_file(rel_wiring, cli_rel, strict_clean_app_prefixes=strict_prefixes) == []

    # Non-build_* imports, wildcard/module imports, cross-module wiring, and infra remain forbidden
    for snippet in [
        "from app.organization.audit.wiring import SqlAlchemyAuditRepository\n",
        "from app.organization.audit.wiring import sk\n",
        "from app.organization.audit.wiring import *\n",
        "import app.organization.audit.wiring\n",
        "from app.organization.audit import wiring\n",
        "from .. import wiring\n",
        "from ..wiring import get_outbox_repository_port\n",
        "from app.shared_kernel.wiring import get_mail_port\n",
        "from app.organization.branches.wiring import build_branch_service\n",
        "from app.organization.audit.infrastructure.repository import SqlAlchemyOutboxRepository\n",
        "from app.shared_kernel.infrastructure.mail.smtp_mail import SmtpMailAdapter\n",
    ]:
        bad = _write(tmp_path, cli_rel, snippet)
        assert "ARCH504" in _rules(
            scan_file(bad, cli_rel, strict_clean_app_prefixes=strict_prefixes)
        ), f"Expected ARCH504 in CLI for:\n{snippet}"

    # Un-allowlisted rogue *_cli.py filename CANNOT import even its own wiring.py
    rogue_rel = "app/organization/audit/application/rogue_cli.py"
    rogue = _write(
        tmp_path,
        rogue_rel,
        "from app.organization.audit.wiring import build_audit_service\n",
    )
    assert "ARCH504" in _rules(
        scan_file(rogue, rogue_rel, strict_clean_app_prefixes=strict_prefixes)
    )


def test_arch905_strict_public_gateway_forbids_sqlalchemy_when_opted_in(
    tmp_path: Path,
) -> None:
    rel = "app/modules/commerce/public.py"
    strict_prefixes = ("app/modules/",)

    clean = _write(
        tmp_path,
        rel,
        (
            "from __future__ import annotations\n"
            "from app.shared_kernel.domain.ports import TransactionHandle\n\n"
            "def record_entry(conn: TransactionHandle | None = None) -> None:\n"
            "    _ = conn\n"
        ),
    )
    assert scan_file(clean, rel, strict_public_no_sqlalchemy_prefixes=strict_prefixes) == []

    sqla_conn = _write(
        tmp_path,
        rel,
        (
            "from sqlalchemy import Connection\n\n"
            "def record_entry(conn: Connection) -> None:\n"
            "    pass\n"
        ),
    )
    # Allowed before strict opt-in (Waves 1-3 compatibility)
    assert "ARCH905" not in _rules(
        scan_file(sqla_conn, rel, strict_public_no_sqlalchemy_prefixes=())
    )
    # Rejected once module prefix is opted in
    assert "ARCH905" in _rules(
        scan_file(sqla_conn, rel, strict_public_no_sqlalchemy_prefixes=strict_prefixes)
    )

    for snippet in [
        "import sqlalchemy\n",
        "from sqlalchemy import text\n",
        "from app.shared_kernel.infrastructure.db.session import company_session\n",
        "from app.shared_kernel.infrastructure.db.session import owner_advisory_lock\n",
        "from app.shared_kernel.infrastructure.db.engine import get_app_engine\n",
        "def f(ctx: object) -> None:\n    company_session(ctx)\n",
        "def f(conn: object) -> None:\n    conn.exec_driver_sql('SELECT 1')\n",
    ]:
        bad = _write(tmp_path, rel, snippet)
        assert "ARCH905" in _rules(
            scan_file(bad, rel, strict_public_no_sqlalchemy_prefixes=strict_prefixes)
        ), f"Expected strict ARCH905 for:\n{snippet}"
