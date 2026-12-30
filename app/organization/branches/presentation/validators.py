from __future__ import annotations

from fastapi import HTTPException

from app.shared_kernel.domain.value_objects import AuthPrincipal


def require_company_wide_branch_creation(principal: AuthPrincipal, company_slug: str) -> None:
    if principal.branch_scope_for(company_slug) is not None:
        raise HTTPException(
            status_code=403,
            detail="Branch-scoped users cannot create new company branches",
        )
