from __future__ import annotations

from fastapi import Depends, Header, HTTPException

from app.shared_kernel.domain.exceptions import AuthenticationError, ValidationError
from app.shared_kernel.domain.value_objects import CompanyContext
from app.shared_kernel.infrastructure.security.jwt_service import decode_customer_portal_token
from app.shared_kernel.presentation.dependencies import get_company_context


def normalize_customer_email(email: str) -> str:
    norm = email.strip().lower()
    if "@" not in norm or len(norm) < 4:
        raise ValidationError("A valid email address is required")
    return norm


def require_customer_email(
    ctx: CompanyContext = Depends(get_company_context),
    authorization: str | None = Header(default=None),
    x_customer_token: str | None = Header(default=None, alias="X-Customer-Token"),
) -> str:
    raw: str | None = None
    if x_customer_token and x_customer_token.strip():
        raw = x_customer_token.strip()
    elif authorization and authorization.lower().startswith("bearer "):
        candidate = authorization.split(" ", 1)[1].strip()
        if candidate:
            raw = candidate

    if not raw:
        raise HTTPException(status_code=401, detail="Missing customer portal authentication token")

    try:
        tok_company, tok_email = decode_customer_portal_token(raw)
    except AuthenticationError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc

    if tok_company != ctx.slug:
        raise HTTPException(
            status_code=403,
            detail="Customer token is not valid for this company",
        )
    return tok_email
