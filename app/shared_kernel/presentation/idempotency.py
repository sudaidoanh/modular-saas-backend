from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from typing import Any

from fastapi import Response

from app.shared_kernel.domain.exceptions import ValidationError
from app.shared_kernel.domain.value_objects import CompanyContext
from app.shared_kernel.infrastructure.db.idempotency_repository import (
    SqlAlchemyIdempotencyRepository,
)


def _hash_payload(payload: Any) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def execute_idempotent(
    idempotency_key: str | None,
    method: str,
    path: str,
    payload: Any,
    response: Response,
    action: Callable[[], dict[str, Any]],
    *,
    ctx: CompanyContext | None = None,
    success_status: int = 200,
) -> dict[str, Any]:
    """Execute a mutating handler with atomic Idempotency-Key deduplication and replay."""
    if idempotency_key is None or not idempotency_key.strip():
        return action()

    clean_key = idempotency_key.strip()
    if len(clean_key) < 4 or len(clean_key) > 128:
        raise ValidationError("Idempotency-Key must be between 4 and 128 characters")

    request_hash = _hash_payload(payload)
    repo = SqlAlchemyIdempotencyRepository()
    state, cached_status, cached_body = repo.begin_request(
        clean_key,
        method.upper(),
        path,
        request_hash,
        ctx=ctx,
    )
    if state == "replayed":
        response.status_code = cached_status if cached_status is not None else success_status
        response.headers["Idempotency-Replayed"] = "true"
        return dict(cached_body) if isinstance(cached_body, dict) else cached_body

    try:
        result = action()
    except Exception:
        repo.abort_request(clean_key, ctx=ctx)
        raise

    repo.complete_request(clean_key, success_status, result, ctx=ctx)
    return result
