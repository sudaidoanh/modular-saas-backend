from __future__ import annotations

from pathlib import Path

import pytest
from scripts.check_architecture import (
    RAW_SQL_PLUMBING_ALLOWLIST,
    Violation,
    classify_file,
    collect_files,
    main,
    scan_file,
    scan_tree,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _write(root: Path, rel_path: str, content: str) -> Path:
    file_path = root / rel_path
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_text(content, encoding="utf-8")
    return file_path


def _rules(violations: list[Violation]) -> set[str]:
    return {v.rule for v in violations}


@pytest.mark.parametrize(
    ("rel_path", "expected_role"),
    [
        ("app/main.py", "entrypoint"),
        ("app/bootstrap/app_factory.py", "bootstrap"),
        ("app/bootstrap/seed.py", "bootstrap"),
        ("app/platform/presentation/router.py", "presentation_router"),
        ("app/modules/commerce/presentation/orders_router.py", "presentation_router"),
        ("app\\modules\\commerce\\presentation\\router.py", "presentation_router"),
        ("app/modules/commerce/presentation/schemas.py", "presentation_schemas"),
        ("app/modules/commerce/presentation/orders_schemas.py", "presentation_schemas"),
        ("app/modules/commerce/presentation/validators.py", "presentation_validators"),
        ("app/modules/commerce/presentation/upload_validators.py", "presentation_validators"),
        ("app/shared_kernel/presentation/dependencies.py", "presentation_dependencies"),
        ("app/shared_kernel/presentation/idempotency.py", "presentation_dependencies"),
        ("app/modules/commerce/presentation/dependencies.py", "presentation_dependencies"),
        (
            "app/shared_kernel/presentation/exception_handlers.py",
            "presentation_exception_handlers",
        ),
        ("app/modules/commerce/application/service.py", "application"),
        ("app/modules/commerce/application/checkout_service.py", "application"),
        ("app/platform/payments/application/use_cases.py", "application"),
        ("app/platform/billing/application/monthly_close_cli.py", "application"),
        ("app/modules/commerce/infrastructure/repository.py", "infrastructure_repository"),
        ("app/modules/commerce/infrastructure/orders_repository.py", "infrastructure_repository"),
        ("app/modules/commerce/infrastructure/models.py", "infrastructure_models"),
        ("app/organization/branches/infrastructure/models.py", "infrastructure_models"),
        ("app/shared_kernel/infrastructure/db/models.py", "infrastructure_models"),
        ("app/modules/commerce/public.py", "module_public_gateway"),
        ("app/organization/branches/public.py", "module_public_gateway"),
        ("app/platform/companies/public.py", "module_public_gateway"),
        ("app/shared_kernel/infrastructure/config.py", "shared_infrastructure"),
        ("app/shared_kernel/infrastructure/cloud/factory.py", "shared_infrastructure"),
        ("app/shared_kernel/infrastructure/db/session.py", "shared_infrastructure"),
        ("app/shared_kernel/infrastructure/mail/smtp_mail.py", "shared_infrastructure"),
        ("app/shared_kernel/infrastructure/payment/sandbox_gateway.py", "shared_infrastructure"),
        ("app/shared_kernel/infrastructure/realtime/ws_hub.py", "shared_infrastructure"),
        (
            "app/shared_kernel/infrastructure/realtime/dynamic_outbox_queue.py",
            "shared_infrastructure",
        ),
        ("app/shared_kernel/infrastructure/security/jwt_service.py", "shared_infrastructure"),
        ("app/shared_kernel/domain/constants.py", "domain"),
        ("app/modules/commerce/domain/entities.py", "domain"),
        ("app/shared_kernel/domain/value_objects.py", "domain"),
        ("app/shared_kernel/domain/exceptions.py", "domain"),
        ("app/shared_kernel/domain/ports.py", "domain"),
        ("app/shared_kernel/domain/gateway_registry.py", "domain"),
        ("app/modules/commerce/domain/rules.py", "domain"),
    ],
)
def test_classify_file_known_roles(rel_path: str, expected_role: str) -> None:
    assert classify_file(rel_path) == expected_role


@pytest.mark.parametrize(
    "rel_path",
    [
        "app/random.py",
        "app/bootstrap/other.py",
        "app/modules/commerce/presentation/helpers.py",
        "app/modules/commerce/presentation/_router.py",
        "app/modules/commerce/application/helpers.py",
        "app/modules/commerce/infrastructure/client.py",
        "app/modules/commerce/domain/helpers.py",
        "app/shared_kernel/infrastructure/misc.py",
        "app/shared_kernel/infrastructure/unknown/adapter.py",
        "app/shared_kernel/presentation/other.py",
    ],
)
def test_classify_file_unknown_returns_none(rel_path: str) -> None:
    assert classify_file(rel_path) is None


def test_arch001_unclassified_file_and_ignores_init_and_pycache(tmp_path: Path) -> None:
    _write(tmp_path, "app/__init__.py", "")
    _write(tmp_path, "app/modules/__init__.py", "")
    _write(tmp_path, "app/modules/__pycache__/stale.py", "x = 1\n")
    _write(tmp_path, "app/modules/commerce/utils.py", "x = 1\n")

    violations = scan_tree(tmp_path)
    assert len(violations) == 1
    assert violations[0].rule == "ARCH001"
    assert violations[0].file == "app/modules/commerce/utils.py"


@pytest.mark.parametrize(
    ("rel_path", "max_lines"),
    [
        ("app/modules/commerce/presentation/router.py", 260),
        ("app/modules/commerce/presentation/schemas.py", 260),
        ("app/modules/commerce/presentation/validators.py", 180),
        ("app/shared_kernel/presentation/dependencies.py", 220),
        ("app/shared_kernel/presentation/exception_handlers.py", 120),
    ],
)
def test_arch002_max_line_limits(tmp_path: Path, rel_path: str, max_lines: int) -> None:
    ok_path = _write(tmp_path, rel_path, "x = 1\n" * max_lines)
    assert "ARCH002" not in _rules(scan_file(ok_path, rel_path))

    over_path = _write(tmp_path, rel_path, "x = 1\n" * (max_lines + 1))
    violations = scan_file(over_path, rel_path)
    assert "ARCH002" in _rules(violations)


def test_arch101_router_forbids_basemodel_direct_and_aliased(tmp_path: Path) -> None:
    rel = "app/modules/commerce/presentation/router.py"

    direct = _write(
        tmp_path,
        rel,
        "from pydantic import BaseModel\nclass CreateOrder(BaseModel):\n    name: str\n",
    )
    assert "ARCH101" in _rules(scan_file(direct, rel))

    aliased = _write(
        tmp_path,
        rel,
        "from pydantic import BaseModel as Schema\nclass CreateOrder(Schema):\n    name: str\n",
    )
    assert "ARCH101" in _rules(scan_file(aliased, rel))

    mod_aliased = _write(
        tmp_path,
        rel,
        "import pydantic as p\nclass CreateOrder(p.BaseModel):\n    name: str\n",
    )
    assert "ARCH101" in _rules(scan_file(mod_aliased, rel))


def test_arch102_router_forbids_pydantic_validators_direct_and_aliased(tmp_path: Path) -> None:
    rel = "app/modules/commerce/presentation/router.py"

    field_val = _write(
        tmp_path,
        rel,
        (
            "from pydantic import field_validator as fv\n"
            "class Helper:\n"
            "    @fv('email')\n"
            "    def check(cls, v: str) -> str:\n"
            "        return v\n"
        ),
    )
    assert "ARCH102" in _rules(scan_file(field_val, rel))

    model_val = _write(
        tmp_path,
        rel,
        (
            "import pydantic\n"
            "class Helper:\n"
            "    @pydantic.model_validator(mode='after')\n"
            "    def check(self) -> 'Helper':\n"
            "        return self\n"
        ),
    )
    assert "ARCH102" in _rules(scan_file(model_val, rel))


def test_arch103_router_forbids_sqlalchemy_and_db_sessions(tmp_path: Path) -> None:
    rel = "app/modules/commerce/presentation/router.py"

    for snippet in [
        "import sqlalchemy\n",
        "from sqlalchemy import text\n",
        "def f() -> None:\n    text('SELECT 1')\n",
        "def f(ctx: object) -> None:\n    company_session(ctx)\n",
        "def f(ctx: object) -> None:\n    company_read_only_session(ctx)\n",
        "def f() -> None:\n    control_session()\n",
        "def f() -> None:\n    admin_transaction()\n",
        (
            "from app.shared_kernel.infrastructure.db.session import company_session as cs\n"
            "def f(ctx: object) -> None:\n"
            "    cs(ctx)\n"
        ),
    ]:
        path = _write(tmp_path, rel, snippet)
        assert "ARCH103" in _rules(scan_file(path, rel)), f"Expected ARCH103 for:\n{snippet}"


def test_arch104_router_forbids_repository_class(tmp_path: Path) -> None:
    rel = "app/modules/commerce/presentation/router.py"
    path = _write(tmp_path, rel, "class InlineOrderRepository:\n    pass\n")
    assert "ARCH104" in _rules(scan_file(path, rel))


def test_arch105_router_forbids_repo_imports_including_nested_and_allows_shared_di(
    tmp_path: Path,
) -> None:
    rel = "app/modules/commerce/presentation/router.py"

    for snippet in [
        "from app.modules.commerce.infrastructure.repository import CommerceRepo\n",
        "from app.modules.commerce.infrastructure.orders_repository import OrdersRepo\n",
        "import app.modules.commerce.infrastructure.repository\n",
        "from app.modules.commerce.infrastructure import repository\n",
        "from ..infrastructure.repository import CommerceRepo\n",
        (
            "def get_orders() -> None:\n"
            "    from app.modules.commerce.infrastructure.repository import CommerceRepo\n"
            "    _ = CommerceRepo\n"
        ),
    ]:
        path = _write(tmp_path, rel, snippet)
        assert "ARCH105" in _rules(scan_file(path, rel)), f"Expected ARCH105 for:\n{snippet}"

    allowed = _write(
        tmp_path,
        rel,
        (
            "from fastapi import APIRouter, Depends\n"
            "from app.shared_kernel.infrastructure.cloud.factory import CloudServices\n"
            "from app.shared_kernel.infrastructure.mail.smtp_mail import SmtpMailAdapter\n"
            "from app.shared_kernel.infrastructure.payment.sandbox_gateway import (\n"
            "    SandboxPaymentGateway,\n"
            ")\n"
            "router = APIRouter()\n"
        ),
    )
    assert scan_file(allowed, rel) == []


def test_arch201_202_203_presentation_schemas_rules(tmp_path: Path) -> None:
    rel = "app/modules/commerce/presentation/schemas.py"

    f201 = _write(tmp_path, rel, "from fastapi import HTTPException\n")
    assert "ARCH201" in _rules(scan_file(f201, rel))

    f202 = _write(tmp_path, rel, "@router.get('/items')\ndef list_items() -> None:\n    pass\n")
    assert "ARCH202" in _rules(scan_file(f202, rel))

    for snippet in [
        "from sqlalchemy import text\n",
        "def f(ctx: object) -> None:\n    company_session(ctx)\n",
        "class OrderRepository:\n    pass\n",
    ]:
        f203 = _write(tmp_path, rel, snippet)
        assert "ARCH203" in _rules(scan_file(f203, rel)), f"Expected ARCH203 for:\n{snippet}"

    clean = _write(
        tmp_path,
        rel,
        (
            "from pydantic import BaseModel, field_validator\n"
            "class OrderCreate(BaseModel):\n"
            "    sku: str\n"
            "    @field_validator('sku')\n"
            "    @classmethod\n"
            "    def strip_sku(cls, v: str) -> str:\n"
            "        return v.strip()\n"
        ),
    )
    assert scan_file(clean, rel) == []


def test_arch301_302_303_presentation_validators_rules(tmp_path: Path) -> None:
    rel = "app/modules/commerce/presentation/validators.py"

    for snippet in [
        "from fastapi import APIRouter\n",
        "from fastapi import FastAPI\n",
        "import fastapi\napp = fastapi.FastAPI()\n",
        "@router.post('/upload')\ndef up() -> None:\n    pass\n",
    ]:
        f301 = _write(tmp_path, rel, snippet)
        assert "ARCH301" in _rules(scan_file(f301, rel)), f"Expected ARCH301 for:\n{snippet}"

    f302 = _write(
        tmp_path,
        rel,
        "from pydantic import BaseModel as Schema\nclass Bad(Schema):\n    x: int\n",
    )
    assert "ARCH302" in _rules(scan_file(f302, rel))

    for snippet in [
        "import sqlalchemy\n",
        "def f() -> None:\n    control_session()\n",
        "class BadRepository:\n    pass\n",
    ]:
        f303 = _write(tmp_path, rel, snippet)
        assert "ARCH303" in _rules(scan_file(f303, rel)), f"Expected ARCH303 for:\n{snippet}"

    clean = _write(
        tmp_path,
        rel,
        (
            "from fastapi import HTTPException, UploadFile\n"
            "def validate_upload(file: UploadFile) -> str:\n"
            "    if not file.filename:\n"
            "        raise HTTPException(status_code=400, detail='missing filename')\n"
            "    return file.filename\n"
        ),
    )
    assert scan_file(clean, rel) == []


def test_arch401_and_arch402_dependencies_and_exception_handlers(tmp_path: Path) -> None:
    dep_rel = "app/shared_kernel/presentation/dependencies.py"
    for snippet in [
        "from sqlalchemy import text\n",
        "def f() -> None:\n    control_session()\n",
        "def f(ctx: object) -> None:\n    company_session(ctx)\n",
        "def f() -> None:\n    admin_transaction()\n",
        "from pydantic import BaseModel as M\nclass DepPayload(M):\n    x: str\n",
    ]:
        path = _write(tmp_path, dep_rel, snippet)
        assert "ARCH401" in _rules(scan_file(path, dep_rel)), f"Expected ARCH401 for:\n{snippet}"

    exc_rel = "app/shared_kernel/presentation/exception_handlers.py"
    for snippet in [
        "import sqlalchemy\n",
        "def f() -> None:\n    text('SELECT 1')\n",
        "from pydantic import BaseModel\nclass ErrModel(BaseModel):\n    msg: str\n",
    ]:
        path = _write(tmp_path, exc_rel, snippet)
        assert "ARCH402" in _rules(scan_file(path, exc_rel)), f"Expected ARCH402 for:\n{snippet}"


def test_arch501_502_503_application_rules(tmp_path: Path) -> None:
    rel = "app/modules/commerce/application/service.py"

    f501 = _write(tmp_path, rel, "from fastapi import HTTPException\n")
    assert "ARCH501" in _rules(scan_file(f501, rel))

    f502 = _write(
        tmp_path,
        rel,
        "from pydantic import BaseModel as DTO\nclass OrderCmd(DTO):\n    sku: str\n",
    )
    assert "ARCH502" in _rules(scan_file(f502, rel))

    for snippet in [
        "from sqlalchemy import text\n",
        "def f() -> None:\n    text('SELECT 1')\n",
        "def f(ctx: object) -> None:\n    company_session(ctx)\n",
        "def f(ctx: object) -> None:\n    company_read_only_session(ctx)\n",
        "def f() -> None:\n    control_session()\n",
        "def f() -> None:\n    admin_transaction()\n",
        (
            "from app.shared_kernel.infrastructure.db.session import control_session as cs\n"
            "def f() -> None:\n"
            "    cs()\n"
        ),
    ]:
        f503 = _write(tmp_path, rel, snippet)
        assert "ARCH503" in _rules(scan_file(f503, rel)), f"Expected ARCH503 for:\n{snippet}"


def test_arch601_602_603_604_infrastructure_repository_rules(tmp_path: Path) -> None:
    rel = "app/modules/commerce/infrastructure/repository.py"

    f601 = _write(tmp_path, rel, "from fastapi import Depends\n")
    assert "ARCH601" in _rules(scan_file(f601, rel))

    f602 = _write(
        tmp_path,
        rel,
        "from pydantic import BaseModel as Row\nclass OrderRow(Row):\n    id: str\n",
    )
    assert "ARCH602" in _rules(scan_file(f602, rel))

    f603 = _write(tmp_path, rel, "@router.get('/orders')\ndef fetch() -> None:\n    pass\n")
    assert "ARCH603" in _rules(scan_file(f603, rel))

    f604_direct = _write(
        tmp_path,
        rel,
        "def provision() -> None:\n    admin_transaction()\n",
    )
    assert "ARCH604" in _rules(scan_file(f604_direct, rel))

    f604_aliased = _write(
        tmp_path,
        rel,
        (
            "from app.shared_kernel.infrastructure.db.session import admin_transaction as at\n"
            "def provision() -> None:\n"
            "    at()\n"
        ),
    )
    assert "ARCH604" in _rules(scan_file(f604_aliased, rel))

    allowlisted_rel = "app/platform/companies/infrastructure/repository.py"
    allowlisted = _write(
        tmp_path,
        allowlisted_rel,
        (
            "from sqlalchemy import select\n"
            "from app.shared_kernel.infrastructure.db.session import admin_transaction\n"
            "class SqlAlchemyCompanyRepository:\n"
            "    def provision(self) -> None:\n"
            "        with admin_transaction() as conn:\n"
            "            conn.execute(select(1))\n"
        ),
    )
    assert scan_file(allowlisted, allowlisted_rel) == []


def test_arch605_shared_infrastructure_and_config_basesettings_allowed(tmp_path: Path) -> None:
    mail_rel = "app/shared_kernel/infrastructure/mail/smtp_mail.py"
    for snippet in [
        "from fastapi import HTTPException\n",
        "from pydantic import BaseModel\nclass MailPayload(BaseModel):\n    to: str\n",
        "@router.post('/send')\ndef send() -> None:\n    pass\n",
    ]:
        bad = _write(tmp_path, mail_rel, snippet)
        assert "ARCH605" in _rules(scan_file(bad, mail_rel)), f"Expected ARCH605 for:\n{snippet}"

    cfg_rel = "app/shared_kernel/infrastructure/config.py"
    cfg = _write(
        tmp_path,
        cfg_rel,
        (
            "from pydantic_settings import BaseSettings, SettingsConfigDict\n"
            "class Settings(BaseSettings):\n"
            "    model_config = SettingsConfigDict(extra='ignore')\n"
            "    jwt_secret: str = 'secret'\n"
        ),
    )
    assert scan_file(cfg, cfg_rel) == []


def test_arch701_702_domain_rules(tmp_path: Path) -> None:
    rel = "app/modules/commerce/domain/entities.py"

    for snippet in [
        "from fastapi import HTTPException\n",
        "import sqlalchemy\n",
        "from pydantic import BaseModel\n",
    ]:
        f701 = _write(tmp_path, rel, snippet)
        assert "ARCH701" in _rules(scan_file(f701, rel)), f"Expected ARCH701 for:\n{snippet}"

    for snippet in [
        "from app.modules.commerce.application.service import CommerceService\n",
        "from app.modules.commerce.infrastructure.repository import CommerceRepo\n",
        "from app.modules.commerce.presentation.schemas import OrderSchema\n",
        "from ..infrastructure.repository import CommerceRepo\n",
        (
            "def bad_helper() -> None:\n"
            "    from app.modules.commerce.application.service import CommerceService\n"
            "    _ = CommerceService\n"
        ),
    ]:
        f702 = _write(tmp_path, rel, snippet)
        assert "ARCH702" in _rules(scan_file(f702, rel)), f"Expected ARCH702 for:\n{snippet}"


def test_clean_multi_layer_bounded_context_passes_and_cli_works(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(tmp_path, "app/__init__.py", "")
    _write(tmp_path, "app/main.py", "from app.bootstrap.app_factory import create_app\n")
    _write(tmp_path, "app/bootstrap/app_factory.py", "def create_app() -> None:\n    pass\n")
    _write(tmp_path, "app/bootstrap/seed.py", "def seed() -> None:\n    pass\n")
    _write(
        tmp_path,
        "app/shared_kernel/infrastructure/config.py",
        (
            "from pydantic_settings import BaseSettings\n"
            "class Settings(BaseSettings):\n"
            "    env: str = 'dev'\n"
        ),
    )
    _write(
        tmp_path,
        "app/shared_kernel/domain/exceptions.py",
        "class DomainError(Exception):\n    pass\n",
    )
    _write(
        tmp_path,
        "app/shared_kernel/presentation/dependencies.py",
        (
            "from fastapi import Header\n"
            "def get_slug(x_slug: str = Header()) -> str:\n"
            "    return x_slug\n"
        ),
    )
    _write(
        tmp_path,
        "app/shared_kernel/presentation/exception_handlers.py",
        "from fastapi import FastAPI\ndef register_handlers(app: FastAPI) -> None:\n    pass\n",
    )
    _write(
        tmp_path,
        "app/modules/commerce/domain/entities.py",
        "from dataclasses import dataclass\n@dataclass(frozen=True)\nclass Order:\n    sku: str\n",
    )
    _write(
        tmp_path,
        "app/modules/commerce/domain/ports.py",
        (
            "from typing import Protocol\n"
            "class OrderRepo(Protocol):\n"
            "    def save(self, sku: str) -> None: ...\n"
        ),
    )
    _write(
        tmp_path,
        "app/modules/commerce/application/service.py",
        (
            "from app.modules.commerce.domain.entities import Order\n"
            "class CommerceService:\n"
            "    def build(self, sku: str) -> Order:\n"
            "        return Order(sku=sku)\n"
        ),
    )
    _write(
        tmp_path,
        "app/modules/commerce/infrastructure/repository.py",
        (
            "from sqlalchemy import select\n"
            "from app.shared_kernel.infrastructure.db.session import company_session\n"
            "class SqlAlchemyCommerceRepository:\n"
            "    def ping(self, ctx: object) -> None:\n"
            "        with company_session(ctx) as conn:\n"
            "            conn.execute(select(1))\n"
        ),
    )
    _write(
        tmp_path,
        "app/modules/commerce/presentation/schemas.py",
        "from pydantic import BaseModel\nclass OrderIn(BaseModel):\n    sku: str\n",
    )
    _write(
        tmp_path,
        "app/modules/commerce/presentation/validators.py",
        "from fastapi import HTTPException\ndef check_sku(sku: str) -> str:\n    return sku\n",
    )
    _write(
        tmp_path,
        "app/modules/commerce/presentation/router.py",
        (
            "from fastapi import APIRouter\n"
            "from app.modules.commerce.application.service import CommerceService\n"
            "from app.modules.commerce.presentation.schemas import OrderIn\n"
            "router = APIRouter()\n"
            "@router.post('/orders')\n"
            "def create_order(body: OrderIn) -> dict[str, str]:\n"
            "    order = CommerceService().build(body.sku)\n"
            "    return {'sku': order.sku}\n"
        ),
    )

    assert scan_tree(tmp_path) == []

    rc = main(["--root", str(tmp_path)])
    assert rc == 0
    out = capsys.readouterr().out
    assert "0 violation" in out.lower()

    # Add a violation in another scope and verify --scope isolation + non-zero exit
    _write(tmp_path, "app/platform/presentation/bad_file.py", "x = 1\n")
    assert main(["--root", str(tmp_path), "--scope", "app/modules/commerce"]) == 0
    _ = capsys.readouterr()

    rc_fail = main(["--root", str(tmp_path), "--scope", "app/platform"])
    assert rc_fail == 1
    fail_out = capsys.readouterr().out
    assert "app/platform/presentation/bad_file.py:1 [ARCH001]" in fail_out


def test_missing_explicit_scope_raises_and_cli_exits_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(tmp_path, "app/main.py", "x = 1\n")

    with pytest.raises(FileNotFoundError, match="app/does_not_exist"):
        collect_files(tmp_path, scopes=["app/does_not_exist"])

    with pytest.raises(FileNotFoundError, match="app/does_not_exist"):
        scan_tree(tmp_path, scopes=["app/does_not_exist"])

    rc = main(["--root", str(tmp_path), "--scope", "app/does_not_exist"])
    assert rc == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "app/does_not_exist" in captured.err


def test_arch702_ignores_stdlib_and_external_outer_layer_names(tmp_path: Path) -> None:
    rel = "app/modules/commerce/domain/entities.py"
    clean = _write(
        tmp_path,
        rel,
        (
            "import email.mime.application\n"
            "from email.mime.application import MIMEApplication\n"
            "from external_pkg.presentation.types import Layout\n"
            "from external_pkg.infrastructure import client\n"
            "from some_lib import application\n"
            "__all__ = ['MIMEApplication', 'Layout', 'client', 'application', 'email']\n"
        ),
    )
    assert scan_file(clean, rel) == []


def test_arch105_blocks_package_level_wildcard_and_shared_db_imports(tmp_path: Path) -> None:
    rel = "app/modules/commerce/presentation/router.py"

    for snippet in [
        "from app.modules.commerce import infrastructure\n",
        "import app.modules.commerce.infrastructure\n",
        "from .. import infrastructure\n",
        "from app.modules.commerce.infrastructure import *\n",
        "from app.shared_kernel.infrastructure.cloud.factory import *\n",
        "from app.shared_kernel.infrastructure.db.session import company_session\n",
        "from app.shared_kernel.infrastructure.db import session\n",
        "from app.shared_kernel.infrastructure import db\n",
        "import app.shared_kernel.infrastructure.db.session\n",
        "from app.modules.commerce.infrastructure import CommerceRepo\n",
    ]:
        path = _write(tmp_path, rel, snippet)
        assert "ARCH105" in _rules(scan_file(path, rel)), f"Expected ARCH105 for:\n{snippet}"


def test_arch203_and_arch303_block_repo_package_wildcard_and_db_imports(tmp_path: Path) -> None:
    forbidden_snippets = [
        "from app.modules.commerce.infrastructure.repository import CommerceRepo\n",
        "from app.modules.commerce import infrastructure\n",
        "import app.modules.commerce.infrastructure\n",
        "from app.modules.commerce.infrastructure import *\n",
        "from app.shared_kernel.infrastructure.db.session import company_session\n",
        "from app.shared_kernel.infrastructure import db\n",
        "import app.shared_kernel.infrastructure.db.session\n",
    ]

    for rel, expected_rule in [
        ("app/modules/commerce/presentation/schemas.py", "ARCH203"),
        ("app/modules/commerce/presentation/validators.py", "ARCH303"),
    ]:
        for snippet in forbidden_snippets:
            path = _write(tmp_path, rel, snippet)
            assert expected_rule in _rules(scan_file(path, rel)), (
                f"Expected {expected_rule} in {rel} for:\n{snippet}"
            )


def test_arch801_entrypoint_and_bootstrap_restrictions(tmp_path: Path) -> None:
    for rel in ("app/main.py", "app/bootstrap/app_factory.py"):
        for snippet in [
            "from fastapi import APIRouter\nrouter = APIRouter()\n"
            "@router.get('/x')\ndef x() -> None:\n    pass\n",
            "from pydantic import BaseModel\nclass Payload(BaseModel):\n    x: int\n",
            "from sqlalchemy import text\n",
            "def f() -> None:\n    text('SELECT 1')\n",
            "def f(ctx: object) -> None:\n    company_session(ctx)\n",
            "def f() -> None:\n    control_session()\n",
            "def f() -> None:\n    admin_transaction()\n",
        ]:
            path = _write(tmp_path, rel, snippet)
            assert "ARCH801" in _rules(scan_file(path, rel)), (
                f"Expected ARCH801 in {rel} for:\n{snippet}"
            )

    seed_rel = "app/bootstrap/seed.py"
    seed_allowed = _write(
        tmp_path,
        seed_rel,
        (
            "from sqlalchemy import select\n"
            "from app.shared_kernel.infrastructure.db.session import (\n"
            "    admin_transaction, company_session, control_session\n"
            ")\n"
            "def seed(ctx: object) -> None:\n"
            "    with admin_transaction() as c:\n"
            "        c.execute(select(1))\n"
            "    with control_session() as c:\n"
            "        c.execute(select(1))\n"
            "    with company_session(ctx) as c:\n"
            "        c.execute(select(1))\n"
        ),
    )
    assert scan_file(seed_allowed, seed_rel) == []

    for snippet in [
        "from pydantic import BaseModel\nclass Bad(BaseModel):\n    x: int\n",
        "@router.get('/seed')\ndef run() -> None:\n    pass\n",
    ]:
        bad_seed = _write(tmp_path, seed_rel, snippet)
        assert "ARCH801" in _rules(scan_file(bad_seed, seed_rel))


def test_arch604_shared_infrastructure_admin_transaction_allowlist(tmp_path: Path) -> None:
    db_rel = "app/shared_kernel/infrastructure/db/migrations.py"
    db_ok = _write(
        tmp_path,
        db_rel,
        (
            "from app.shared_kernel.infrastructure.db.session import admin_transaction\n"
            "def run() -> None:\n"
            "    with admin_transaction():\n"
            "        pass\n"
        ),
    )
    assert scan_file(db_ok, db_rel) == []

    for rel in (
        "app/shared_kernel/infrastructure/cloud/factory.py",
        "app/shared_kernel/infrastructure/mail/smtp_mail.py",
        "app/shared_kernel/infrastructure/payment/sandbox_gateway.py",
        "app/shared_kernel/infrastructure/security/jwt_service.py",
        "app/shared_kernel/infrastructure/config.py",
    ):
        for snippet in [
            "def f() -> None:\n    admin_transaction()\n",
            (
                "from app.shared_kernel.infrastructure.db.session import admin_transaction as at\n"
                "def f() -> None:\n"
                "    at()\n"
            ),
        ]:
            path = _write(tmp_path, rel, snippet)
            assert "ARCH604" in _rules(scan_file(path, rel)), (
                f"Expected ARCH604 in {rel} for:\n{snippet}"
            )


def test_arch501_application_forbids_router_decorators(tmp_path: Path) -> None:
    rel = "app/modules/commerce/application/service.py"
    for snippet in [
        "@router.get('/orders')\ndef list_orders() -> None:\n    pass\n",
        "@api_router.post('/orders')\ndef create_order() -> None:\n    pass\n",
    ]:
        path = _write(tmp_path, rel, snippet)
        assert "ARCH501" in _rules(scan_file(path, rel)), f"Expected ARCH501 for:\n{snippet}"


def test_arch502_and_arch602_forbid_pydantic_imports(tmp_path: Path) -> None:
    for rel, expected_rule in [
        ("app/modules/commerce/application/service.py", "ARCH502"),
        ("app/modules/commerce/infrastructure/repository.py", "ARCH602"),
    ]:
        for snippet in [
            "import pydantic\n",
            "from pydantic import Field\n",
            "from pydantic import TypeAdapter\n",
        ]:
            path = _write(tmp_path, rel, snippet)
            assert expected_rule in _rules(scan_file(path, rel)), (
                f"Expected {expected_rule} in {rel} for:\n{snippet}"
            )


def test_arch101_router_forbids_create_model_and_schema_subclasses(tmp_path: Path) -> None:
    rel = "app/modules/commerce/presentation/router.py"
    for snippet in [
        "from pydantic import create_model\nM = create_model('Sneaky', x=(int, ...))\n",
        "from pydantic import create_model as cm\nM = cm('Sneaky', x=(int, ...))\n",
        "import pydantic\nM = pydantic.create_model('Sneaky', x=(int, ...))\n",
        "import pydantic as p\nM = p.create_model('Sneaky', x=(int, ...))\n",
        (
            "from .schemas import ProductCreateRequest\n"
            "class Sneaky(ProductCreateRequest):\n"
            "    pass\n"
        ),
        (
            "from app.modules.commerce.presentation.orders_schemas import OrderCreate as OC\n"
            "class Sneaky(OC):\n"
            "    pass\n"
        ),
        (
            "from app.modules.commerce.presentation import schemas\n"
            "class Sneaky(schemas.ProductCreateRequest):\n"
            "    pass\n"
        ),
    ]:
        path = _write(tmp_path, rel, snippet)
        assert "ARCH101" in _rules(scan_file(path, rel)), f"Expected ARCH101 for:\n{snippet}"


def test_arch604_owner_transaction_allowlist(tmp_path: Path) -> None:
    for rel in (
        "app/modules/commerce/infrastructure/repository.py",
        "app/platform/billing/infrastructure/repository.py",
        "app/shared_kernel/infrastructure/mail/smtp_mail.py",
    ):
        for snippet in [
            "def f() -> None:\n    owner_transaction()\n",
            "def f(ctx: object) -> None:\n    owner_company_read_session(ctx)\n",
            (
                "from app.shared_kernel.infrastructure.db.session import owner_transaction as ot\n"
                "def f() -> None:\n"
                "    ot()\n"
            ),
            (
                "from app.shared_kernel.infrastructure.db.session import (\n"
                "    owner_company_read_session as ocrs,\n"
                ")\n"
                "def f(ctx: object) -> None:\n"
                "    ocrs(ctx)\n"
            ),
        ]:
            path = _write(tmp_path, rel, snippet)
            assert "ARCH604" in _rules(scan_file(path, rel)), (
                f"Expected ARCH604 in {rel} for:\n{snippet}"
            )

    for allowed_rel in (
        "app/shared_kernel/infrastructure/db/migrations.py",
        "app/platform/companies/infrastructure/repository.py",
        "app/platform/billing/infrastructure/owner_billing_repository.py",
        "app/platform/billing/infrastructure/owner_retention_repository.py",
        "app/bootstrap/seed.py",
    ):
        ok_path = _write(
            tmp_path,
            allowed_rel,
            (
                "from app.shared_kernel.infrastructure.db.session import (\n"
                "    owner_company_read_session,\n"
                "    owner_transaction,\n"
                ")\n"
                "def run(ctx: object) -> None:\n"
                "    with owner_transaction():\n"
                "        pass\n"
                "    with owner_company_read_session(ctx):\n"
                "        pass\n"
            ),
        )
        assert scan_file(ok_path, allowed_rel) == [], f"Expected 0 violations for {allowed_rel}"


def test_arch901_strict_module_isolation_repo_wide(tmp_path: Path) -> None:
    """ARCH901 blocks absolute, relative, and package cross-module imports repo-wide."""
    bad_cases: list[tuple[str, str]] = [
        # Absolute cross-module repo / service / model / domain / presentation imports
        (
            "app/modules/commerce/application/service.py",
            "from app.modules.inventory.infrastructure.repository import (\n"
            "    SqlAlchemyInventoryRepository,\n"
            ")\n",
        ),
        (
            "app/modules/commerce/infrastructure/repository.py",
            "from app.organization.branches.infrastructure.models import BranchModel\n",
        ),
        (
            "app/organization/kanban/application/service.py",
            "from app.organization.identity.application.service import IdentityService\n",
        ),
        (
            "app/platform/billing/application/service.py",
            "from app.platform.companies.infrastructure.repository import (\n"
            "    SqlAlchemyCompanyRepository,\n"
            ")\n",
        ),
        (
            "app/platform/application/service.py",
            "from app.platform.plans.infrastructure.repository import SqlAlchemyPlanRepository\n",
        ),
        (
            "app/modules/commerce/public.py",
            "from app.modules.inventory.domain.entities import StockItem\n",
        ),
        # Relative cross-module bypasses
        (
            "app/modules/commerce/application/service.py",
            "from ...inventory.infrastructure import repository\n",
        ),
        (
            "app/organization/kanban/infrastructure/repository.py",
            "from ...branches.infrastructure.models import BranchModel\n",
        ),
        (
            "app/platform/billing/infrastructure/repository.py",
            "from ...companies.infrastructure.repository import SqlAlchemyCompanyRepository\n",
        ),
        # Bare cross-module package imports
        (
            "app/modules/commerce/application/service.py",
            "import app.organization.branches\n",
        ),
        (
            "app/modules/commerce/application/service.py",
            "from app.platform import companies\n",
        ),
    ]
    for rel, snippet in bad_cases:
        path = _write(tmp_path, rel, snippet)
        assert "ARCH901" in _rules(scan_file(path, rel)), (
            f"Expected ARCH901 in {rel} for:\n{snippet}"
        )

    # Valid cross-module public.py gateway imports + own module + shared_kernel
    good_rel = "app/modules/commerce/application/service.py"
    good_path = _write(
        tmp_path,
        good_rel,
        (
            "from app.organization.branches import public as branches_public\n"
            "from app.organization.branches.public import get_branch_by_id\n"
            "import app.modules.inventory.public as inventory_public\n"
            "from app.modules.commerce.domain.entities import Order\n"
            "from app.shared_kernel.domain.value_objects import CompanyContext\n"
            "__all__ = ['branches_public', 'get_branch_by_id', 'inventory_public', "
            "'Order', 'CompanyContext']\n"
        ),
    )
    assert scan_file(good_path, good_rel) == []


def test_arch902_shared_kernel_zero_reverse_dependencies(tmp_path: Path) -> None:
    """ARCH902 blocks any import from shared_kernel into modules/organization/platform/bootstrap."""
    for rel in (
        "app/shared_kernel/presentation/dependencies.py",
        "app/shared_kernel/infrastructure/db/session.py",
        "app/shared_kernel/domain/value_objects.py",
    ):
        for snippet in (
            "from app.platform.companies.public import get_company_by_slug\n",
            "from app.organization.audit.public import record_audit_event\n",
            "from app.modules.commerce.public import count_commerce_summary\n",
            "from app.bootstrap.seed import bootstrap_and_seed\n",
        ):
            path = _write(tmp_path, rel, snippet)
            assert "ARCH902" in _rules(scan_file(path, rel)), (
                f"Expected ARCH902 in {rel} for:\n{snippet}"
            )


def test_arch903_zero_runtime_to_bootstrap_leaks(tmp_path: Path) -> None:
    """ARCH903 blocks every runtime module (including shared_kernel) from importing bootstrap."""
    for rel in (
        "app/platform/application/service.py",
        "app/modules/commerce/application/service.py",
        "app/organization/workspace/infrastructure/repository.py",
        "app/shared_kernel/presentation/dependencies.py",
    ):
        for snippet in (
            "from app.bootstrap.seed import bootstrap_and_seed\n",
            "from app.bootstrap.app_factory import create_app\n",
            "import app.bootstrap\n",
        ):
            path = _write(tmp_path, rel, snippet)
            assert "ARCH903" in _rules(scan_file(path, rel)), (
                f"Expected ARCH903 in {rel} for:\n{snippet}"
            )


def test_arch904_zero_raw_sql_in_repos_models_and_seed(tmp_path: Path) -> None:
    """ARCH904 blocks text() and exec_driver_sql() in all business repos, models, and seed.py."""
    assert set(RAW_SQL_PLUMBING_ALLOWLIST) == {
        "app/organization/isolation/infrastructure/repository.py"
    }

    for rel in (
        "app/modules/commerce/infrastructure/repository.py",
        "app/organization/branches/infrastructure/repository.py",
        "app/platform/billing/infrastructure/repository.py",
        "app/modules/commerce/infrastructure/models.py",
        "app/shared_kernel/infrastructure/db/idempotency_repository.py",
        "app/shared_kernel/infrastructure/security/principal_repository.py",
        "app/bootstrap/seed.py",
    ):
        for snippet in (
            (
                "from sqlalchemy import text\n"
                "def f(c: object) -> None:\n"
                "    c.execute(text('SELECT 1'))\n"
            ),
            (
                "import sqlalchemy as sa\n"
                "def f(c: object) -> None:\n"
                "    c.execute(sa.text('SELECT 1'))\n"
            ),
            "def f(conn: object) -> None:\n    conn.exec_driver_sql('SELECT 1')\n",
            "def f(conn: object) -> None:\n    fn = conn.exec_driver_sql\n    fn('SELECT 1')\n",
        ):
            path = _write(tmp_path, rel, snippet)
            assert "ARCH904" in _rules(scan_file(path, rel)), (
                f"Expected ARCH904 in {rel} for:\n{snippet}"
            )

    # seed.py is also forbidden from directly importing module repositories
    bad_seed_repo = _write(
        tmp_path,
        "app/bootstrap/seed.py",
        (
            "from app.platform.companies.infrastructure.repository import (\n"
            "    SqlAlchemyCompanyRepository,\n"
            ")\n"
        ),
    )
    assert "ARCH801" in _rules(scan_file(bad_seed_repo, "app/bootstrap/seed.py"))

    # Allowlisted isolation repository may still use text() for PostgreSQL RLS proof
    iso_rel = "app/organization/isolation/infrastructure/repository.py"
    iso_ok = _write(
        tmp_path,
        iso_rel,
        (
            "from sqlalchemy import text\n"
            "from app.shared_kernel.infrastructure.db.session import company_session\n"
            "def probe(ctx: object) -> None:\n"
            "    with company_session(ctx) as conn:\n"
            "        conn.execute(text('SELECT 1'))\n"
        ),
    )
    assert scan_file(iso_ok, iso_rel) == []


def test_arch905_strict_public_gateway_contract(tmp_path: Path) -> None:
    """ARCH905 blocks FastAPI, Pydantic, text(), exec_driver_sql(), ORM models & ORM bases."""
    for rel in (
        "app/organization/branches/public.py",
        "app/modules/commerce/public.py",
    ):
        for snippet in (
            "from fastapi import HTTPException\n",
            "from pydantic import BaseModel\n",
            "from sqlalchemy import text\n",
            "def f(conn: object) -> None:\n    conn.exec_driver_sql('SELECT 1')\n",
            "from app.organization.branches.infrastructure.models import BranchModel\n",
            "from app.organization.branches.infrastructure import models\n",
            "from app.shared_kernel.infrastructure.db.orm import ControlBase\n",
            (
                "from app.shared_kernel.infrastructure.db.orm import TenantBase\n"
                "class LeakModel(TenantBase):\n"
                "    pass\n"
            ),
        ):
            path = _write(tmp_path, rel, snippet)
            assert "ARCH905" in _rules(scan_file(path, rel)), (
                f"Expected ARCH905 in {rel} for:\n{snippet}"
            )

    # Cross-module internal import from public.py triggers ARCH901
    bad_cross = _write(
        tmp_path,
        "app/organization/branches/public.py",
        "from app.organization.audit.infrastructure.repository import SqlAlchemyAuditRepository\n",
    )
    assert "ARCH901" in _rules(scan_file(bad_cross, "app/organization/branches/public.py"))

    # Clean public.py gateway passes
    clean_rel = "app/organization/branches/public.py"
    clean_path = _write(
        tmp_path,
        clean_rel,
        (
            "from __future__ import annotations\n"
            "from app.organization.branches.wiring import get_branch_repository_port\n"
            "from app.shared_kernel.domain.ports import TransactionHandle\n"
            "from app.shared_kernel.domain.value_objects import CompanyContext\n"
            "def count_branches(\n"
            "    ctx: CompanyContext, *, conn: TransactionHandle | None = None\n"
            ") -> int:\n"
            "    return get_branch_repository_port().count_branches(ctx, conn=conn)\n"
        ),
    )
    assert scan_file(clean_path, clean_rel) == []


def test_bootstrap_seed_orm_idempotent_and_preserves_force_rls() -> None:
    """bootstrap_and_seed() has zero raw text(), is 100% idempotent, and preserves FORCE RLS."""
    from sqlalchemy import func, select

    from app.bootstrap.seed import bootstrap_and_seed
    from app.modules.blog.infrastructure.models import BlogPostModel
    from app.modules.commerce.infrastructure.models import CategoryModel, ProductModel
    from app.modules.hrm.infrastructure.models import EmployeeModel
    from app.modules.inventory.infrastructure.models import BranchInventoryModel
    from app.modules.lookup.infrastructure.models import LookupRecordModel
    from app.organization.branches.infrastructure.models import BranchModel
    from app.organization.identity.infrastructure.models import (
        CompanyMembershipModel,
        UserModel,
    )
    from app.organization.isolation import public as isolation_public
    from app.organization.kanban.infrastructure.models import KanbanTaskModel
    from app.organization.workspace.infrastructure.models import WorkspaceUiConfigModel
    from app.platform.companies import public as companies_public
    from app.platform.support.infrastructure.models import (
        PlatformMessageModel,
        SupportTicketMessageModel,
        SupportTicketModel,
    )
    from app.shared_kernel.domain.constants import ModuleKey
    from app.shared_kernel.domain.value_objects import CompanyContext
    from app.shared_kernel.infrastructure.db.session import company_session, control_session

    # 1. Static check: seed.py passes strict architecture rules with zero violations
    seed_path = REPO_ROOT / "app/bootstrap/seed.py"
    assert scan_file(seed_path, "app/bootstrap/seed.py") == []

    def _snapshot() -> dict[str, object]:
        with control_session() as conn:
            ctrl_counts = {
                "users": int(
                    conn.execute(select(func.count()).select_from(UserModel)).scalar_one()
                ),
                "memberships": int(
                    conn.execute(
                        select(func.count()).select_from(CompanyMembershipModel)
                    ).scalar_one()
                ),
                "platform_messages": int(
                    conn.execute(
                        select(func.count()).select_from(PlatformMessageModel)
                    ).scalar_one()
                ),
                "support_tickets": int(
                    conn.execute(select(func.count()).select_from(SupportTicketModel)).scalar_one()
                ),
                "support_ticket_messages": int(
                    conn.execute(
                        select(func.count()).select_from(SupportTicketMessageModel)
                    ).scalar_one()
                ),
            }

        tenant_counts: dict[str, dict[str, int]] = {}
        for slug in ("kuro-group", "volt-labs"):
            ctx = companies_public.get_company_by_slug(slug)
            assert ctx is not None, f"Seeded tenant '{slug}' missing"
            with company_session(ctx) as conn:
                counts: dict[str, int] = {
                    "branches": int(
                        conn.execute(select(func.count()).select_from(BranchModel)).scalar_one()
                    ),
                    "workspace_ui_configs": int(
                        conn.execute(
                            select(func.count()).select_from(WorkspaceUiConfigModel)
                        ).scalar_one()
                    ),
                    "categories": int(
                        conn.execute(select(func.count()).select_from(CategoryModel)).scalar_one()
                    ),
                    "products": int(
                        conn.execute(select(func.count()).select_from(ProductModel)).scalar_one()
                    ),
                    "branch_inventory": int(
                        conn.execute(
                            select(func.count()).select_from(BranchInventoryModel)
                        ).scalar_one()
                    ),
                    "lookup_records": int(
                        conn.execute(
                            select(func.count()).select_from(LookupRecordModel)
                        ).scalar_one()
                    ),
                    "blog_posts": int(
                        conn.execute(select(func.count()).select_from(BlogPostModel)).scalar_one()
                    ),
                    "kanban_tasks": int(
                        conn.execute(select(func.count()).select_from(KanbanTaskModel)).scalar_one()
                    ),
                }
                if ctx.has_module(ModuleKey.HRM):
                    counts["employees"] = int(
                        conn.execute(select(func.count()).select_from(EmployeeModel)).scalar_one()
                    )
                tenant_counts[slug] = counts
        return {"control": ctrl_counts, "tenants": tenant_counts}

    # 2. Run bootstrap_and_seed() twice back-to-back and verify exact idempotency
    bootstrap_and_seed()
    first = _snapshot()
    bootstrap_and_seed()
    second = _snapshot()
    assert second == first

    kuro_counts = first["tenants"]["kuro-group"]
    assert isinstance(kuro_counts, dict)
    assert kuro_counts["branches"] >= 2
    assert kuro_counts["workspace_ui_configs"] == 1
    assert kuro_counts["categories"] >= 2
    assert kuro_counts["products"] >= 2
    assert kuro_counts["branch_inventory"] >= 2
    assert kuro_counts["employees"] >= 2
    assert kuro_counts["lookup_records"] >= 1
    assert kuro_counts["blog_posts"] >= 1
    assert kuro_counts["kanban_tasks"] >= 4

    # 3. Verify 27-table FORCE RLS proof remains intact on seeded tenants
    for slug, min_tables in (("kuro-group", 27), ("volt-labs", 25)):
        ctx_or_none: CompanyContext | None = companies_public.get_company_by_slug(slug)
        assert ctx_or_none is not None
        proof = isolation_public.run_isolation_proof(ctx_or_none)
        assert proof["layer_1_schema"]["passed"] is True
        assert proof["layer_2_db_role"]["passed"] is True
        assert proof["layer_3_force_rls"]["all_tables_forced"] is True
        assert proof["layer_3_force_rls"]["passed"] is True
        assert len(proof["layer_3_force_rls"]["tables"]) >= min_tables


def test_arch504_arch802_and_strict_arch905_global_lock_across_all_tiers(tmp_path: Path) -> None:
    """Global Wave 4 lock: ARCH504, ARCH802, and strict ARCH905 apply to 100% of app/."""
    # 1. ARCH504 active across modules, organization, and platform by default (zero allowlist)
    for app_rel in (
        "app/modules/commerce/application/service.py",
        "app/organization/workspace/application/service.py",
        "app/platform/application/service.py",
        "app/platform/billing/application/service.py",
        "app/platform/payments/application/use_cases.py",
        "app/platform/support/application/service.py",
    ):
        for snippet in (
            "from app.shared_kernel.infrastructure.config import get_settings\n",
            "from app.shared_kernel.wiring import get_mail_port\n",
            "from ..infrastructure.repository import Repo\n",
            "from ..wiring import build_service\n",
        ):
            bad = _write(tmp_path, app_rel, snippet)
            assert "ARCH504" in _rules(scan_file(bad, app_rel)), (
                f"Expected ARCH504 in {app_rel} for:\n{snippet}"
            )

    # 2. ARCH802 active on module_wiring across every tier including DB package & wildcard bypasses
    for wiring_rel in (
        "app/shared_kernel/wiring.py",
        "app/modules/commerce/wiring.py",
        "app/organization/audit/wiring.py",
        "app/platform/wiring.py",
        "app/platform/billing/wiring.py",
    ):
        for snippet in (
            "from app.shared_kernel.infrastructure import db\n",
            "import app.shared_kernel.infrastructure.db\n",
            "from app.shared_kernel.infrastructure.db import *\n",
            "from app.shared_kernel.infrastructure import *\n",
            "from sqlalchemy import Connection\n",
            "class SneakyAdapter:\n    pass\n",
        ):
            bad = _write(tmp_path, wiring_rel, snippet)
            assert "ARCH802" in _rules(scan_file(bad, wiring_rel)), (
                f"Expected ARCH802 in {wiring_rel} for:\n{snippet}"
            )

    # 3. Strict ARCH905 (zero sqlalchemy / shared_kernel.infrastructure.db) across all 3 tiers
    for pub_rel in (
        "app/modules/commerce/public.py",
        "app/organization/branches/public.py",
        "app/platform/plans/public.py",
        "app/platform/companies/public.py",
        "app/platform/billing/public.py",
        "app/platform/payments/public.py",
        "app/platform/support/public.py",
    ):
        for snippet in (
            "from sqlalchemy import Connection\n",
            "import sqlalchemy\n",
            "from app.shared_kernel.infrastructure.db.session import control_session\n",
        ):
            bad = _write(tmp_path, pub_rel, snippet)
            assert "ARCH905" in _rules(scan_file(bad, pub_rel)), (
                f"Expected strict ARCH905 in {pub_rel} for:\n{snippet}"
            )


def test_full_app_tree_passes_architecture_scanner() -> None:
    scanned_files = collect_files(REPO_ROOT)
    assert len(scanned_files) >= 70, f"Expected >= 70 app files, scanned {len(scanned_files)}"
    violations = scan_tree(REPO_ROOT)
    formatted = "\n".join(f"{v.file}:{v.line} [{v.rule}] {v.message}" for v in violations)
    assert violations == [], f"Architecture violations found:\n{formatted}"
