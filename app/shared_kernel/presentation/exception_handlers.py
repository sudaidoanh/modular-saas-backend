from __future__ import annotations

from typing import NoReturn

from fastapi import HTTPException

from app.shared_kernel.domain.exceptions import (
    AuthenticationError,
    AuthorizationError,
    ConflictError,
    DomainError,
    ForbiddenRoleError,
    InvalidWebhookSignatureError,
    NotFoundError,
    RateLimitError,
    ValidationError,
)


def raise_http_from_domain(exc: DomainError) -> NoReturn:
    if isinstance(exc, RateLimitError):
        raise HTTPException(
            status_code=429,
            detail=str(exc),
            headers={"Retry-After": str(exc.retry_after_seconds)},
        ) from exc
    if isinstance(exc, (AuthenticationError, InvalidWebhookSignatureError)):
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    if isinstance(exc, (ForbiddenRoleError, AuthorizationError)):
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if isinstance(exc, NotFoundError):
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if isinstance(exc, ConflictError):
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if isinstance(exc, ValidationError):
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    raise HTTPException(status_code=400, detail=str(exc)) from exc
