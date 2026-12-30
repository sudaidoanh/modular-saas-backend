from __future__ import annotations

from pathlib import Path

import pytest
from scripts.check_architecture import (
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
            "from sqlalchemy import text\n"
            "from app.shared_kernel.infrastructure.db.session import admin_transaction\n"
            "class SqlAlchemyCompanyRepository:\n"
            "    def provision(self) -> None:\n"
            "        with admin_transaction() as conn:\n"
            "            conn.execute(text('SELECT 1'))\n"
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
            "from sqlalchemy import text\n"
            "from app.shared_kernel.infrastructure.db.session import company_session\n"
            "class SqlAlchemyCommerceRepository:\n"
            "    def ping(self, ctx: object) -> None:\n"
            "        with company_session(ctx) as conn:\n"
            "            conn.execute(text('SELECT 1'))\n"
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
            "from sqlalchemy import text\n"
            "from app.shared_kernel.infrastructure.db.session import (\n"
            "    admin_transaction, company_session, control_session\n"
            ")\n"
            "def seed(ctx: object) -> None:\n"
            "    with admin_transaction() as c:\n"
            "        c.execute(text('SELECT 1'))\n"
            "    with control_session() as c:\n"
            "        c.execute(text('SELECT 1'))\n"
            "    with company_session(ctx) as c:\n"
            "        c.execute(text('SELECT 1'))\n"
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


def test_full_app_tree_passes_architecture_scanner() -> None:
    scanned_files = collect_files(REPO_ROOT)
    assert len(scanned_files) >= 70, f"Expected >= 70 app files, scanned {len(scanned_files)}"
    violations = scan_tree(REPO_ROOT)
    formatted = "\n".join(f"{v.file}:{v.line} [{v.rule}] {v.message}" for v in violations)
    assert violations == [], f"Architecture violations found:\n{formatted}"
