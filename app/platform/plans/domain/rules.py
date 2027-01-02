from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from app.shared_kernel.domain.exceptions import ValidationError
from app.shared_kernel.domain.rules import (
    calculate_discounted_module_price as _calculate_shared_discounted_price,
)

MIN_PLAN_PRICE_CENTS = 0
MIN_MAX_BRANCHES = 1
MIN_MODULE_DISCOUNT_PCT = 0
MAX_MODULE_DISCOUNT_PCT = 90


def _require_int(
    value: Any,
    field_name: str,
    *,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{field_name} must be an integer")
    if minimum is not None and value < minimum:
        raise ValidationError(f"{field_name} must be >= {minimum}")
    if maximum is not None and value > maximum:
        raise ValidationError(f"{field_name} must be <= {maximum}")
    return value


def calculate_plan_module_price(
    base_price_cents: int,
    discount_pct: int,
    is_default_free: bool = False,
) -> int:
    """Calculate the effective monthly price (cents) for a module under a plan's discount."""
    if not isinstance(is_default_free, bool):
        raise ValidationError("is_default_free must be a boolean")
    _require_int(base_price_cents, "base_price_cents", minimum=MIN_PLAN_PRICE_CENTS)
    _require_int(
        discount_pct,
        "discount_pct",
        minimum=MIN_MODULE_DISCOUNT_PCT,
        maximum=MAX_MODULE_DISCOUNT_PCT,
    )
    if is_default_free:
        return 0
    return _calculate_shared_discounted_price(base_price_cents, discount_pct)


def calculate_plan_bundle_total_cents(
    plan_monthly_price_cents: int,
    module_specs: Sequence[tuple[int, bool]],
    discount_pct: int,
) -> int:
    """Compute monthly total (base plan + all discounted active modules) in integer cents."""
    base_plan = _require_int(
        plan_monthly_price_cents, "plan_monthly_price_cents", minimum=MIN_PLAN_PRICE_CENTS
    )
    discount = _require_int(
        discount_pct,
        "discount_pct",
        minimum=MIN_MODULE_DISCOUNT_PCT,
        maximum=MAX_MODULE_DISCOUNT_PCT,
    )
    modules_total = sum(
        calculate_plan_module_price(base_price, discount, is_free)
        for base_price, is_free in module_specs
    )
    return base_plan + modules_total


def validate_plan_update_fields(data: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize mutable fields on a subscription plan update payload."""
    updates: dict[str, Any] = {}

    if "monthly_price_cents" in data and data["monthly_price_cents"] is not None:
        price = data["monthly_price_cents"]
        if isinstance(price, bool) or not isinstance(price, int) or price < MIN_PLAN_PRICE_CENTS:
            raise ValidationError("monthly_price_cents must be an integer >= 0")
        updates["monthly_price_cents"] = price

    if "max_branches" in data and data["max_branches"] is not None:
        max_branches = data["max_branches"]
        if (
            isinstance(max_branches, bool)
            or not isinstance(max_branches, int)
            or max_branches < MIN_MAX_BRANCHES
        ):
            raise ValidationError("max_branches must be an integer >= 1")
        updates["max_branches"] = max_branches

    if "module_discount_pct" in data and data["module_discount_pct"] is not None:
        discount_pct = data["module_discount_pct"]
        if (
            isinstance(discount_pct, bool)
            or not isinstance(discount_pct, int)
            or discount_pct < MIN_MODULE_DISCOUNT_PCT
            or discount_pct > MAX_MODULE_DISCOUNT_PCT
        ):
            raise ValidationError("module_discount_pct must be an integer between 0 and 90")
        updates["module_discount_pct"] = discount_pct

    if "description" in data and data["description"] is not None:
        description = data["description"]
        if not isinstance(description, str) or not description.strip():
            raise ValidationError("description must be a non-empty string")
        updates["description"] = description.strip()

    return updates
