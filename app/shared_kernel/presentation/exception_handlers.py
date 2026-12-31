from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import NoReturn

from fastapi import FastAPI, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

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
from app.shared_kernel.infrastructure.observability.request_context import (
    REQUEST_ID_HEADER,
    get_company_slug,
    get_request_id,
)

logger = logging.getLogger(__name__)


def _resolve_request_id(request: Request) -> str | None:
    active = get_request_id()
    if active is not None:
        return active
    state_req_id = getattr(request.state, "request_id", None)
    return str(state_req_id) if isinstance(state_req_id, str) and state_req_id else None


def _headers_with_request_id(
    request: Request,
    existing: Mapping[str, str] | None = None,
) -> tuple[str | None, dict[str, str]]:
    req_id = _resolve_request_id(request)
    headers = dict(existing) if existing else {}
    if req_id is not None:
        headers[REQUEST_ID_HEADER] = req_id
    return req_id, headers


def register_exception_handlers(app: FastAPI) -> None:
    """Attach uniform error handlers guaranteeing X-Request-ID & request_id in JSON responses."""

    @app.exception_handler(StarletteHTTPException)
    async def _http_exception_handler(request: Request, exc: StarletteHTTPException) -> Response:
        req_id, headers = _headers_with_request_id(request, exc.headers)
        if exc.status_code in {204, 304}:
            return Response(status_code=exc.status_code, headers=headers)
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.detail, "request_id": req_id},
            headers=headers,
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_exception_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        req_id, headers = _headers_with_request_id(request)
        return JSONResponse(
            status_code=422,
            content={"detail": jsonable_encoder(exc.errors()), "request_id": req_id},
            headers=headers,
        )

    @app.exception_handler(Exception)
    async def _unhandled_exception_handler(request: Request, _exc: Exception) -> JSONResponse:
        req_id, headers = _headers_with_request_id(request)
        company_slug = get_company_slug() or getattr(request.state, "company_slug", None)
        logger.exception(
            "unhandled_exception",
            extra={
                "request_id": req_id,
                "company_slug": company_slug,
                "method": request.method,
                "path": request.url.path,
            },
        )
        return JSONResponse(
            status_code=500,
            content={"detail": "Internal server error", "request_id": req_id},
            headers=headers,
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
