from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import HTTPException

from app.shared_kernel.domain.constants import OrderStatus
from app.shared_kernel.domain.exceptions import ValidationError
from app.shared_kernel.domain.value_objects import AuthPrincipal
from app.shared_kernel.infrastructure.security.sanitizers import validate_safe_url
from app.shared_kernel.presentation.dependencies import enforce_branch_scope


def validate_product_image_url(image_url: str | None) -> str | None:
    return validate_safe_url(image_url, "image_url", allow_relative=True)


def parse_uuid(value: str, field_name: str) -> UUID:
    try:
        return UUID(value)
    except ValueError as exc:
        raise ValidationError(f"Invalid {field_name}: '{value}'") from exc


def assert_product_branch_mutable(
    principal: AuthPrincipal,
    company_slug: str,
    product_branch_id: str | None,
) -> None:
    scope = principal.branch_scope_for(company_slug)
    if scope is not None and product_branch_id is None:
        raise HTTPException(
            status_code=403,
            detail=(
                f"Forbidden: user is scoped to branch '{scope}' and "
                "cannot modify company-wide products"
            ),
        )
    enforce_branch_scope(principal, company_slug, product_branch_id)


def validate_order_items(items: list[dict[str, Any]]) -> None:
    if not items:
        raise ValidationError("Order must contain at least one item")
    for item in items:
        parse_uuid(str(item["product_id"]), "product_id")
        if int(item["quantity"]) < 1:
            raise ValidationError("Order item quantity must be at least 1")


def validate_order_status(status: str) -> str:
    if status not in {s.value for s in OrderStatus}:
        raise ValidationError(f"Invalid order status '{status}'")
    return status


def validate_refund_input(amount_cents: int, reason: str) -> str:
    if amount_cents <= 0:
        raise ValidationError("Refund amount must be greater than zero")
    clean_reason = reason.strip()
    if len(clean_reason) < 3:
        raise ValidationError("Refund reason must be at least 3 characters")
    return clean_reason
