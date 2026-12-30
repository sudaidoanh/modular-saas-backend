from __future__ import annotations

from uuid import UUID

from app.shared_kernel.domain.exceptions import ValidationError


def parse_uuid(value: str, field_name: str) -> UUID:
    try:
        return UUID(value)
    except ValueError as exc:
        raise ValidationError(f"Invalid {field_name}: '{value}'") from exc


def validate_stock_upsert_input(branch_id: str, product_id: str, stock_qty: int) -> None:
    parse_uuid(branch_id, "branch_id")
    parse_uuid(product_id, "product_id")
    if stock_qty < 0:
        raise ValidationError("stock_qty must be >= 0")


def validate_stock_transfer_input(
    product_id: str,
    from_branch_id: str,
    to_branch_id: str,
    quantity: int,
) -> None:
    parse_uuid(product_id, "product_id")
    from_uuid = parse_uuid(from_branch_id, "from_branch_id")
    to_uuid = parse_uuid(to_branch_id, "to_branch_id")
    if quantity <= 0:
        raise ValidationError("Transfer quantity must be greater than zero")
    if from_uuid == to_uuid:
        raise ValidationError("Source and destination branches must differ")
