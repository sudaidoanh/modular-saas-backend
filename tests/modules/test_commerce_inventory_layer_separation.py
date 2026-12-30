from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import FastAPI, HTTPException
from scripts.check_architecture import scan_tree

from app.modules.commerce.application.service import CommerceApplicationService
from app.modules.commerce.infrastructure.catalog_repository import SqlAlchemyCatalogRepository
from app.modules.commerce.infrastructure.order_repository import SqlAlchemyOrderRepository
from app.modules.commerce.infrastructure.repository import SqlAlchemyCommerceRepository
from app.modules.commerce.presentation import (
    catalog_router,
    orders_router,
    public_catalog_router,
)
from app.modules.commerce.presentation import router as commerce_router
from app.modules.commerce.presentation import schemas as commerce_schemas
from app.modules.commerce.presentation.validators import (
    assert_product_branch_mutable,
    validate_order_items,
    validate_order_status,
    validate_refund_input,
)
from app.modules.commerce.presentation.validators import parse_uuid as parse_commerce_uuid
from app.modules.inventory.application.service import InventoryApplicationService
from app.modules.inventory.infrastructure.repository import SqlAlchemyInventoryRepository
from app.modules.inventory.presentation import router as inventory_router
from app.modules.inventory.presentation import schemas as inventory_schemas
from app.modules.inventory.presentation.validators import parse_uuid as parse_inventory_uuid
from app.modules.inventory.presentation.validators import (
    validate_stock_transfer_input,
    validate_stock_upsert_input,
)
from app.platform.companies.infrastructure.repository import SqlAlchemyCompanyRepository
from app.shared_kernel.domain.constants import Role
from app.shared_kernel.domain.exceptions import ValidationError
from app.shared_kernel.domain.value_objects import AuthPrincipal, MembershipClaim

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_commerce_and_inventory_pass_architecture_scanner() -> None:
    violations = scan_tree(
        REPO_ROOT,
        scopes=["app/modules/commerce", "app/modules/inventory"],
    )
    assert violations == [], f"Unexpected architecture violations: {violations}"


def test_commerce_and_inventory_layer_modules_and_routes_exist() -> None:
    for schema_name in (
        "CategoryCreateRequest",
        "CategoryUpdateRequest",
        "ProductCreateRequest",
        "ProductUpdateRequest",
        "OrderItemInput",
        "OrderCreateRequest",
        "OrderStatusUpdateRequest",
        "OrderRefundRequest",
    ):
        assert hasattr(commerce_schemas, schema_name)

    for schema_name in ("InventoryUpsertRequest", "StockTransferRequest"):
        assert hasattr(inventory_schemas, schema_name)

    assert len(catalog_router.router.routes) == 10
    assert len(public_catalog_router.router.routes) == 2
    assert len(orders_router.router.routes) == 6
    probe_app = FastAPI()
    probe_app.include_router(commerce_router.router)
    openapi_paths = probe_app.openapi()["paths"]
    assert sum(len(methods) for methods in openapi_paths.values()) == 18
    assert len(inventory_router.router.routes) == 4

    catalog_repo = SqlAlchemyCatalogRepository()
    order_repo = SqlAlchemyOrderRepository()
    facade = SqlAlchemyCommerceRepository(catalog=catalog_repo, orders=order_repo)
    assert facade is not None
    assert SqlAlchemyInventoryRepository() is not None


def test_commerce_and_inventory_validators_enforce_guards() -> None:
    branch_a = str(uuid4())
    branch_b = str(uuid4())
    branch_scoped = AuthPrincipal(
        user_id=uuid4(),
        email="mgr@kuro.dev",
        full_name="Branch Manager",
        is_platform_admin=False,
        memberships={
            "kuro-group": MembershipClaim(role=Role.BRANCH_MANAGER, branch_id=branch_a),
        },
    )
    company_wide = AuthPrincipal(
        user_id=uuid4(),
        email="owner@kuro.dev",
        full_name="Company Owner",
        is_platform_admin=False,
        memberships={
            "kuro-group": MembershipClaim(role=Role.COMPANY_OWNER, branch_id=None),
        },
    )

    assert str(parse_commerce_uuid(branch_a, "branch_id")) == branch_a
    with pytest.raises(ValidationError):
        parse_commerce_uuid("not-a-uuid", "branch_id")

    assert_product_branch_mutable(company_wide, "kuro-group", None)
    assert_product_branch_mutable(branch_scoped, "kuro-group", branch_a)
    with pytest.raises(HTTPException) as exc_wide:
        assert_product_branch_mutable(branch_scoped, "kuro-group", None)
    assert exc_wide.value.status_code == 403
    with pytest.raises(HTTPException) as exc_other:
        assert_product_branch_mutable(branch_scoped, "kuro-group", branch_b)
    assert exc_other.value.status_code == 403

    with pytest.raises(ValidationError):
        validate_order_items([])
    with pytest.raises(ValidationError):
        validate_order_items([{"product_id": "bad-uuid", "quantity": 1}])
    with pytest.raises(ValidationError):
        validate_order_items([{"product_id": branch_a, "quantity": 0}])
    validate_order_items([{"product_id": branch_a, "quantity": 2}])

    assert validate_order_status("paid") == "paid"
    with pytest.raises(ValidationError):
        validate_order_status("nonexistent_status")

    assert validate_refund_input(500, "  Damaged item  ") == "Damaged item"
    with pytest.raises(ValidationError):
        validate_refund_input(0, "Valid reason")
    with pytest.raises(ValidationError):
        validate_refund_input(500, "no")

    assert str(parse_inventory_uuid(branch_a, "branch_id")) == branch_a
    with pytest.raises(ValidationError):
        parse_inventory_uuid("not-a-uuid", "branch_id")

    validate_stock_upsert_input(branch_a, branch_b, 0)
    with pytest.raises(ValidationError):
        validate_stock_upsert_input(branch_a, branch_b, -1)

    validate_stock_transfer_input(str(uuid4()), branch_a, branch_b, 5)
    with pytest.raises(ValidationError):
        validate_stock_transfer_input(str(uuid4()), branch_a, branch_a, 5)
    with pytest.raises(ValidationError):
        validate_stock_transfer_input(str(uuid4()), branch_a, branch_b, 0)


def test_commerce_and_inventory_application_services_read_paths() -> None:
    ctx = SqlAlchemyCompanyRepository().get_active_company_by_slug("kuro-group")

    commerce_service = CommerceApplicationService()
    categories = commerce_service.list_categories(ctx)
    assert isinstance(categories, list)

    facade_categories = SqlAlchemyCommerceRepository().list_categories(ctx)
    assert len(facade_categories) == len(categories)

    products, product_total = commerce_service.list_products_paginated(ctx, page=1, page_size=5)
    assert isinstance(products, list)
    assert product_total >= len(products)

    orders, order_total = commerce_service.list_orders_paginated(ctx, page=1, page_size=5)
    assert isinstance(orders, list)
    assert order_total >= len(orders)

    inventory_service = InventoryApplicationService()
    stock_rows = inventory_service.list_inventory(ctx)
    assert isinstance(stock_rows, list)

    transfers = inventory_service.list_transfers(ctx)
    assert isinstance(transfers, list)
