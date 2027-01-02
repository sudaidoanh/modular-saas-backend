from __future__ import annotations

from collections.abc import Sequence

from app.modules.commerce.domain.entities import OrderLineInput, OrderTotals
from app.shared_kernel.domain.constants import PLATFORM_COMMISSION_RATE_BPS
from app.shared_kernel.domain.exceptions import ForbiddenRoleError, ValidationError
from app.shared_kernel.domain.value_objects import AuthPrincipal


def compute_order_totals(
    lines: Sequence[OrderLineInput],
    commission_rate_bps: int = PLATFORM_COMMISSION_RATE_BPS,
) -> OrderTotals:
    if not lines:
        raise ValidationError("Order must contain at least one item")
    if isinstance(commission_rate_bps, bool) or not isinstance(commission_rate_bps, int):
        raise ValidationError("commission_rate_bps must be an integer >= 0")
    if commission_rate_bps < 0:
        raise ValidationError("commission_rate_bps must be >= 0")
    subtotal_cents = sum(ln.line_total_cents for ln in lines)
    commission_cents = round(subtotal_cents * commission_rate_bps / 10_000)
    return OrderTotals(
        subtotal_cents=subtotal_cents,
        commission_rate_bps=commission_rate_bps,
        commission_cents=commission_cents,
        item_count=len(lines),
    )


def resolve_branch_scope(
    principal: AuthPrincipal,
    company_slug: str,
    target_branch_id: str | None,
) -> str | None:
    scope = principal.branch_scope_for(company_slug)
    if scope is None:
        return target_branch_id
    if target_branch_id is None:
        return scope
    if str(target_branch_id) != str(scope):
        raise ForbiddenRoleError(
            f"Forbidden: user is scoped to branch '{scope}' and "
            f"cannot access branch '{target_branch_id}'"
        )
    return scope


def assert_product_branch_mutable(
    principal: AuthPrincipal,
    company_slug: str,
    product_branch_id: str | None,
) -> None:
    scope = principal.branch_scope_for(company_slug)
    if scope is not None and product_branch_id is None:
        raise ForbiddenRoleError(
            f"Forbidden: user is scoped to branch '{scope}' and cannot modify company-wide products"
        )
    resolve_branch_scope(principal, company_slug, product_branch_id)
