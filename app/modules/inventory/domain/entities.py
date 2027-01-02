from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from app.shared_kernel.domain.exceptions import ValidationError


def _parse_uuid(value: str | UUID, field_name: str) -> UUID:
    if isinstance(value, UUID):
        return value
    try:
        return UUID(value)
    except ValueError as exc:
        raise ValidationError(f"Invalid {field_name}: '{value}'") from exc


@dataclass(frozen=True)
class StockAdjustmentSpec:
    branch_id: UUID
    product_id: UUID
    stock_qty: int

    def __post_init__(self) -> None:
        if isinstance(self.stock_qty, bool) or not isinstance(self.stock_qty, int):
            raise ValidationError("stock_qty must be an integer >= 0")
        if self.stock_qty < 0:
            raise ValidationError("stock_qty must be >= 0")

    @classmethod
    def from_raw(
        cls,
        *,
        branch_id: str | UUID,
        product_id: str | UUID,
        stock_qty: int,
    ) -> StockAdjustmentSpec:
        return cls(
            branch_id=_parse_uuid(branch_id, "branch_id"),
            product_id=_parse_uuid(product_id, "product_id"),
            stock_qty=stock_qty,
        )


@dataclass(frozen=True)
class StockTransferSpec:
    product_id: UUID
    from_branch_id: UUID
    to_branch_id: UUID
    quantity: int
    notes: str = ""

    def __post_init__(self) -> None:
        if isinstance(self.quantity, bool) or not isinstance(self.quantity, int):
            raise ValidationError("Transfer quantity must be an integer > 0")
        if self.quantity <= 0:
            raise ValidationError("Transfer quantity must be greater than zero")
        if self.from_branch_id == self.to_branch_id:
            raise ValidationError("Source and destination branches must differ")

    @classmethod
    def from_raw(
        cls,
        *,
        product_id: str | UUID,
        from_branch_id: str | UUID,
        to_branch_id: str | UUID,
        quantity: int,
        notes: str = "",
    ) -> StockTransferSpec:
        return cls(
            product_id=_parse_uuid(product_id, "product_id"),
            from_branch_id=_parse_uuid(from_branch_id, "from_branch_id"),
            to_branch_id=_parse_uuid(to_branch_id, "to_branch_id"),
            quantity=quantity,
            notes=notes.strip(),
        )
