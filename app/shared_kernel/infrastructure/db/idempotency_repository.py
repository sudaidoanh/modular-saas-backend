from __future__ import annotations

import json
from typing import Any
from uuid import uuid4

from sqlalchemy import text

from app.shared_kernel.domain.exceptions import ConflictError
from app.shared_kernel.domain.value_objects import CompanyContext
from app.shared_kernel.infrastructure.db.session import company_session, control_session


def _decode_json_body(raw: Any) -> Any:
    if isinstance(raw, str):
        return json.loads(raw)
    return raw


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
        if ctx is not None:
            with company_session(ctx) as conn:
                conn.execute(
                    text(
                        "DELETE FROM idempotency_keys "
                        "WHERE company_id = :cid AND idempotency_key = :key "
                        "AND expires_at < NOW()"
                    ),
                    {"cid": ctx.company_id, "key": key},
                )
                inserted = conn.execute(
                    text(
                        "INSERT INTO idempotency_keys "
                        "(id, company_id, idempotency_key, method, path, request_hash, status) "
                        "VALUES (:id, :cid, :key, :method, :path, :rhash, 'processing') "
                        "ON CONFLICT (company_id, idempotency_key) DO NOTHING "
                        "RETURNING id"
                    ),
                    {
                        "id": uuid4(),
                        "cid": ctx.company_id,
                        "key": key,
                        "method": norm_method,
                        "path": path,
                        "rhash": request_hash,
                    },
                ).first()
                if inserted is not None:
                    return ("acquired", None, None)

                existing = (
                    conn.execute(
                        text(
                            "SELECT method, path, request_hash, status, "
                            "response_status, response_body "
                            "FROM idempotency_keys "
                            "WHERE company_id = :cid AND idempotency_key = :key"
                        ),
                        {"cid": ctx.company_id, "key": key},
                    )
                    .mappings()
                    .first()
                )
        else:
            with control_session() as conn:
                conn.execute(
                    text(
                        "DELETE FROM public.platform_idempotency_keys "
                        "WHERE idempotency_key = :key AND expires_at < NOW()"
                    ),
                    {"key": key},
                )
                inserted = conn.execute(
                    text(
                        "INSERT INTO public.platform_idempotency_keys "
                        "(id, idempotency_key, method, path, request_hash, status) "
                        "VALUES (:id, :key, :method, :path, :rhash, 'processing') "
                        "ON CONFLICT (idempotency_key) DO NOTHING "
                        "RETURNING id"
                    ),
                    {
                        "id": uuid4(),
                        "key": key,
                        "method": norm_method,
                        "path": path,
                        "rhash": request_hash,
                    },
                ).first()
                if inserted is not None:
                    return ("acquired", None, None)

                existing = (
                    conn.execute(
                        text(
                            "SELECT method, path, request_hash, status, "
                            "response_status, response_body "
                            "FROM public.platform_idempotency_keys "
                            "WHERE idempotency_key = :key"
                        ),
                        {"key": key},
                    )
                    .mappings()
                    .first()
                )

        if not existing:
            raise ConflictError("A request with this Idempotency-Key is currently in progress")

        if (
            str(existing["request_hash"]).strip() != request_hash
            or str(existing["method"]).upper() != norm_method
            or str(existing["path"]) != path
        ):
            raise ConflictError("Idempotency-Key was already used with a different request payload")

        if str(existing["status"]) == "processing":
            raise ConflictError("A request with this Idempotency-Key is currently in progress")

        cached_status = (
            int(existing["response_status"]) if existing["response_status"] is not None else 200
        )
        return ("replayed", cached_status, _decode_json_body(existing["response_body"]))

    def complete_request(
        self,
        key: str,
        response_status: int,
        response_body: Any,
        *,
        ctx: CompanyContext | None = None,
    ) -> None:
        serialized = json.dumps(response_body, default=str)
        if ctx is not None:
            with company_session(ctx) as conn:
                conn.execute(
                    text(
                        "UPDATE idempotency_keys "
                        "SET status = 'completed', response_status = :rstatus, "
                        "response_body = CAST(:rbody AS jsonb) "
                        "WHERE company_id = :cid AND idempotency_key = :key"
                    ),
                    {
                        "rstatus": response_status,
                        "rbody": serialized,
                        "cid": ctx.company_id,
                        "key": key,
                    },
                )
        else:
            with control_session() as conn:
                conn.execute(
                    text(
                        "UPDATE public.platform_idempotency_keys "
                        "SET status = 'completed', response_status = :rstatus, "
                        "response_body = CAST(:rbody AS jsonb) "
                        "WHERE idempotency_key = :key"
                    ),
                    {
                        "rstatus": response_status,
                        "rbody": serialized,
                        "key": key,
                    },
                )

    def abort_request(
        self,
        key: str,
        *,
        ctx: CompanyContext | None = None,
    ) -> None:
        if ctx is not None:
            with company_session(ctx) as conn:
                conn.execute(
                    text(
                        "DELETE FROM idempotency_keys "
                        "WHERE company_id = :cid AND idempotency_key = :key "
                        "AND status = 'processing'"
                    ),
                    {"cid": ctx.company_id, "key": key},
                )
        else:
            with control_session() as conn:
                conn.execute(
                    text(
                        "DELETE FROM public.platform_idempotency_keys "
                        "WHERE idempotency_key = :key AND status = 'processing'"
                    ),
                    {"key": key},
                )
