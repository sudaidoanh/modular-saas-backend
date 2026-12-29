from __future__ import annotations

import json
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.shared_kernel.domain.constants import ModuleKey, PaymentStatus, Permission
from app.shared_kernel.domain.exceptions import ConflictError, DomainError, NotFoundError
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext
from app.shared_kernel.infrastructure.db.session import company_session
from app.shared_kernel.presentation.dependencies import (
    require_company_permission,
    require_module_enabled,
)
from app.shared_kernel.presentation.exception_handlers import raise_http_from_domain

router = APIRouter(tags=["lookup"])


class LookupRecordCreateRequest(BaseModel):
    record_code: str = Field(..., min_length=3, max_length=64)
    category: str = Field(..., min_length=2, max_length=64)
    subject_name: str = Field(..., min_length=2, max_length=160)
    status_badge: str = "verified"
    summary: str = ""
    details: dict[str, Any] = Field(default_factory=dict)
    query_fee_cents: int = Field(default=250, ge=0)


class LookupOrderCreateRequest(BaseModel):
    record_code: str
    requester_email: str = Field(..., min_length=4, max_length=160)


class SqlAlchemyLookupRepository:
    def list_public_previews(self, ctx: CompanyContext) -> list[dict[str, Any]]:
        with company_session(ctx) as conn:
            rows = (
                conn.execute(
                    text(
                        "SELECT record_code, category, subject_name, status_badge, summary, "
                        "query_fee_cents FROM lookup_records ORDER BY created_at DESC"
                    )
                )
                .mappings()
                .all()
            )
            return [dict(r) for r in rows]

    def create_record(self, ctx: CompanyContext, data: dict[str, Any]) -> dict[str, Any]:
        rid = uuid4()
        try:
            with company_session(ctx) as conn:
                conn.execute(
                    text(
                        "INSERT INTO lookup_records (id, company_id, record_code, category, "
                        "subject_name, status_badge, summary, details_json, query_fee_cents) "
                        "VALUES (:id, :cid, :code, :cat, :subj, :badge, :sum, CAST(:det AS jsonb), "
                        ":fee)"
                    ),
                    {
                        "id": rid,
                        "cid": ctx.company_id,
                        "code": str(data["record_code"]).strip().upper(),
                        "cat": str(data["category"]).strip(),
                        "subj": str(data["subject_name"]).strip(),
                        "badge": str(data.get("status_badge", "verified")),
                        "sum": str(data.get("summary", "")),
                        "det": json.dumps(data.get("details", {})),
                        "fee": int(data.get("query_fee_cents", 250)),
                    },
                )
        except IntegrityError as exc:
            raise ConflictError(f"Lookup record '{data['record_code']}' already exists") from exc
        return {**data, "id": str(rid)}

    def create_paid_lookup_order(
        self, ctx: CompanyContext, record_code: str, requester_email: str
    ) -> dict[str, Any]:
        order_id = uuid4()
        intent_id = f"pi_lookup_{str(uuid4())[:12]}"
        with company_session(ctx) as conn:
            rec = (
                conn.execute(
                    text(
                        "SELECT record_code, subject_name, query_fee_cents "
                        "FROM lookup_records WHERE upper(record_code) = upper(:code)"
                    ),
                    {"code": record_code.strip()},
                )
                .mappings()
                .first()
            )
            if not rec:
                raise NotFoundError(f"Lookup record '{record_code}' not found")
            conn.execute(
                text(
                    "INSERT INTO lookup_orders "
                    "(id, company_id, record_code, requester_email, fee_cents, payment_status, "
                    "intent_id) VALUES (:id, :cid, :code, :email, :fee, :pst, :iid)"
                ),
                {
                    "id": order_id,
                    "cid": ctx.company_id,
                    "code": rec["record_code"],
                    "email": requester_email.strip(),
                    "fee": int(rec["query_fee_cents"]),
                    "pst": PaymentStatus.UNPAID.value,
                    "iid": intent_id,
                },
            )
        return {
            "lookup_order_id": str(order_id),
            "record_code": str(rec["record_code"]),
            "subject_name": str(rec["subject_name"]),
            "fee_cents": int(rec["query_fee_cents"]),
            "intent_id": intent_id,
            "payment_status": PaymentStatus.UNPAID.value,
        }


@router.get("/api/public/lookup")
def list_lookup_previews(
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.LOOKUP)),
) -> list[dict[str, Any]]:
    return SqlAlchemyLookupRepository().list_public_previews(ctx)


@router.post("/api/public/lookup/orders", status_code=201)
def create_lookup_order(
    body: LookupOrderCreateRequest,
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.LOOKUP)),
) -> dict[str, Any]:
    try:
        return SqlAlchemyLookupRepository().create_paid_lookup_order(
            ctx, body.record_code, body.requester_email
        )
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.post("/api/admin/lookup/records", status_code=201)
def create_lookup_record(
    body: LookupRecordCreateRequest,
    ctx: CompanyContext = Depends(require_module_enabled(ModuleKey.LOOKUP)),
    _principal: AuthPrincipal = Depends(require_company_permission(Permission.LOOKUP_MANAGE)),
) -> dict[str, Any]:
    try:
        return SqlAlchemyLookupRepository().create_record(ctx, body.model_dump())
    except DomainError as exc:
        raise_http_from_domain(exc)
