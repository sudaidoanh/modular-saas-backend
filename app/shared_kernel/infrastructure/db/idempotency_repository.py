from __future__ import annotations

import json
from typing import Any
from uuid import uuid4

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.shared_kernel.domain.exceptions import ConflictError
from app.shared_kernel.domain.value_objects import CompanyContext
from app.shared_kernel.infrastructure.db.models import (
    IdempotencyKeyModel,
    PlatformIdempotencyKeyModel,
)
from app.shared_kernel.infrastructure.db.orm import orm_session
from app.shared_kernel.infrastructure.db.session import company_session, control_session
from app.shared_kernel.infrastructure.observability.request_context import get_request_id


def _decode_json_body(raw: Any) -> Any:
    if isinstance(raw, str):
        return json.loads(raw)
    return raw


def _normalize_json_body(raw: Any) -> Any:
    return json.loads(json.dumps(raw, default=str))


class SqlAlchemyIdempotencyRepository:
    def begin_request(
        self,
        key: str,
        method: str,
        path: str,
        request_hash: str,
        *,
        ctx: CompanyContext | None = None,
    ) -> tuple[str, int | None, Any]:
        norm_method = method.upper()
        existing: IdempotencyKeyModel | PlatformIdempotencyKeyModel | None
        if ctx is not None:
            with company_session(ctx) as conn:
                db = orm_session(conn)
                db.execute(
                    delete(IdempotencyKeyModel).where(
                        IdempotencyKeyModel.company_id == ctx.company_id,
                        IdempotencyKeyModel.idempotency_key == key,
                        IdempotencyKeyModel.expires_at < func.now(),
                    )
                )
                inserted = db.execute(
                    pg_insert(IdempotencyKeyModel)
                    .values(
                        id=uuid4(),
                        company_id=ctx.company_id,
                        idempotency_key=key,
                        method=norm_method,
                        path=path,
                        request_hash=request_hash,
                        status="processing",
                        request_id=get_request_id(),
                    )
                    .on_conflict_do_nothing(
                        index_elements=[
                            IdempotencyKeyModel.company_id,
                            IdempotencyKeyModel.idempotency_key,
                        ]
                    )
                    .returning(IdempotencyKeyModel.id)
                ).first()
                if inserted is not None:
                    return ("acquired", None, None)

                existing = db.scalar(
                    select(IdempotencyKeyModel).where(
                        IdempotencyKeyModel.company_id == ctx.company_id,
                        IdempotencyKeyModel.idempotency_key == key,
                    )
                )
        else:
            with control_session() as conn:
                db = orm_session(conn)
                db.execute(
                    delete(PlatformIdempotencyKeyModel).where(
                        PlatformIdempotencyKeyModel.idempotency_key == key,
                        PlatformIdempotencyKeyModel.expires_at < func.now(),
                    )
                )
                inserted = db.execute(
                    pg_insert(PlatformIdempotencyKeyModel)
                    .values(
                        id=uuid4(),
                        idempotency_key=key,
                        method=norm_method,
                        path=path,
                        request_hash=request_hash,
                        status="processing",
                        request_id=get_request_id(),
                    )
                    .on_conflict_do_nothing(
                        index_elements=[PlatformIdempotencyKeyModel.idempotency_key]
                    )
                    .returning(PlatformIdempotencyKeyModel.id)
                ).first()
                if inserted is not None:
                    return ("acquired", None, None)

                existing = db.scalar(
                    select(PlatformIdempotencyKeyModel).where(
                        PlatformIdempotencyKeyModel.idempotency_key == key,
                    )
                )

        if existing is None:
            raise ConflictError("A request with this Idempotency-Key is currently in progress")

        if (
            str(existing.request_hash).strip() != request_hash
            or str(existing.method).upper() != norm_method
            or str(existing.path) != path
        ):
            raise ConflictError("Idempotency-Key was already used with a different request payload")

        if str(existing.status) == "processing":
            raise ConflictError("A request with this Idempotency-Key is currently in progress")

        cached_status = (
            int(existing.response_status) if existing.response_status is not None else 200
        )
        return ("replayed", cached_status, _decode_json_body(existing.response_body))

    def complete_request(
        self,
        key: str,
        response_status: int,
        response_body: Any,
        *,
        ctx: CompanyContext | None = None,
    ) -> None:
        normalized_body = _normalize_json_body(response_body)
        if ctx is not None:
            with company_session(ctx) as conn:
                orm_session(conn).execute(
                    update(IdempotencyKeyModel)
                    .where(
                        IdempotencyKeyModel.company_id == ctx.company_id,
                        IdempotencyKeyModel.idempotency_key == key,
                    )
                    .values(
                        status="completed",
                        response_status=response_status,
                        response_body=normalized_body,
                    )
                )
        else:
            with control_session() as conn:
                orm_session(conn).execute(
                    update(PlatformIdempotencyKeyModel)
                    .where(PlatformIdempotencyKeyModel.idempotency_key == key)
                    .values(
                        status="completed",
                        response_status=response_status,
                        response_body=normalized_body,
                    )
                )

    def abort_request(
        self,
        key: str,
        *,
        ctx: CompanyContext | None = None,
    ) -> None:
        if ctx is not None:
            with company_session(ctx) as conn:
                orm_session(conn).execute(
                    delete(IdempotencyKeyModel).where(
                        IdempotencyKeyModel.company_id == ctx.company_id,
                        IdempotencyKeyModel.idempotency_key == key,
                        IdempotencyKeyModel.status == "processing",
                    )
                )
        else:
            with control_session() as conn:
                orm_session(conn).execute(
                    delete(PlatformIdempotencyKeyModel).where(
                        PlatformIdempotencyKeyModel.idempotency_key == key,
                        PlatformIdempotencyKeyModel.status == "processing",
                    )
                )
