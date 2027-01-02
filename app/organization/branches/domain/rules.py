from __future__ import annotations

from app.shared_kernel.domain.exceptions import ValidationError


def assert_branch_quota_available(
    active_count: int,
    max_branches: int,
    *,
    plan_code: str = "",
) -> None:
    """Enforce subscription branch quota before creating or reactivating a branch."""
    if isinstance(active_count, bool) or not isinstance(active_count, int) or active_count < 0:
        raise ValidationError("active_count must be a non-negative integer")
    if isinstance(max_branches, bool) or not isinstance(max_branches, int) or max_branches < 1:
        raise ValidationError("max_branches must be a positive integer")
    if active_count >= max_branches:
        plan_suffix = f" for plan '{plan_code}'" if plan_code else ""
        raise ValidationError(
            f"Branch limit reached ({max_branches}){plan_suffix}. "
            "Upgrade your subscription plan to add more branches."
        )
