from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from app.shared_kernel.domain.exceptions import ValidationError


@dataclass(frozen=True)
class OrderLineInput:
    product_id: UUID
    quantity: int
    unit_price_cents: int

    def __post_init__(self) -> None:
        if isinstance(self.quantity, bool) or not isinstance(self.quantity, int):
            raise ValidationError("Order item quantity must be an integer >= 1")
        if self.quantity < 1:
            raise ValidationError("Order item quantity must be at least 1")
        if isinstance(self.unit_price_cents, bool) or not isinstance(self.unit_price_cents, int):
            raise ValidationError("unit_price_cents must be an integer >= 0")
        if self.unit_price_cents < 0:
            raise ValidationError("unit_price_cents must be >= 0")

    @property
    def line_total_cents(self) -> int:
        return self.unit_price_cents * self.quantity


@dataclass(frozen=True)
class OrderTotals:
    subtotal_cents: int
    commission_rate_bps: int
    commission_cents: int
    item_count: int
