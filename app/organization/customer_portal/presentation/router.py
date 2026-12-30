from __future__ import annotations

import hashlib
import json
import logging
import secrets
from typing import Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import bindparam, text

from app.shared_kernel.domain.exceptions import (
    AuthenticationError,
    DomainError,
    ValidationError,
)
from app.shared_kernel.domain.value_objects import CompanyContext
from app.shared_kernel.infrastructure.db.session import company_session, control_session
from app.shared_kernel.infrastructure.mail.smtp_mail import SmtpMailAdapter
from app.shared_kernel.infrastructure.security.jwt_service import (
    create_customer_portal_token,
    decode_customer_portal_token,
)
from app.shared_kernel.presentation.dependencies import (
    get_company_context,
    get_mail_adapter,
)
from app.shared_kernel.presentation.exception_handlers import raise_http_from_domain

router = APIRouter(prefix="/api/public/customer", tags=["customer-portal"])
logger = logging.getLogger(__name__)


class CustomerOtpRequest(BaseModel):
    email: str = Field(..., min_length=4, max_length=160)


class CustomerOtpVerifyRequest(BaseModel):
    email: str = Field(..., min_length=4, max_length=160)
    code: str = Field(..., pattern=r"^\d{6}$")


def _normalize_email(email: str) -> str:
    norm = email.strip().lower()
    if "@" not in norm or len(norm) < 4:
        raise ValidationError("A valid email address is required")
    return norm


def _hash_otp(company_id: UUID, norm_email: str, code: str) -> str:
    return hashlib.sha256(f"{company_id}:{norm_email}:{code}".encode()).hexdigest()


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


class SqlAlchemyCustomerPortalRepository:
    def request_code(
        self,
        ctx: CompanyContext,
        email: str,
        mail: SmtpMailAdapter | None = None,
    ) -> dict[str, Any]:
        norm_email = _normalize_email(email)
        code = f"{secrets.randbelow(1_000_000):06d}"
        code_hash = _hash_otp(ctx.company_id, norm_email, code)

        with control_session() as conn:
            conn.execute(
                text(
                    "INSERT INTO public.customer_otp_codes "
                    "(id, company_id, email, code_hash, expires_at) "
                    "VALUES (:id, :cid, :email, :chash, NOW() + INTERVAL '10 minutes')"
                ),
                {
                    "id": uuid4(),
                    "cid": ctx.company_id,
                    "email": norm_email,
                    "chash": code_hash,
                },
            )

        try:
            mailer = mail or SmtpMailAdapter()
            mailer.send_email(
                to_email=norm_email,
                subject=f"[{ctx.name}] Customer Portal Verification Code: {code}",
                body_text=(
                    f"Hello,\n\n"
                    f"Your one-time verification code for {ctx.name} ({ctx.slug}) is: {code}\n"
                    "This code expires in 10 minutes and can only be used once.\n"
                ),
            )
        except Exception:
            logger.warning(
                "Failed to deliver customer OTP email to %s for company %s",
                norm_email,
                ctx.slug,
            )

        return {
            "status": "sent",
            "email": norm_email,
            "expires_in_seconds": 600,
            "sandbox_otp_hint": code,
        }

    def verify_code(self, ctx: CompanyContext, email: str, code: str) -> dict[str, Any]:
        norm_email = _normalize_email(email)
        code_hash = _hash_otp(ctx.company_id, norm_email, code.strip())

        with control_session() as conn:
            consumed = conn.execute(
                text(
                    "UPDATE public.customer_otp_codes "
                    "SET consumed_at = NOW() "
                    "WHERE id = ("
                    "    SELECT id FROM public.customer_otp_codes "
                    "    WHERE company_id = :cid "
                    "      AND lower(email) = lower(:email) "
                    "      AND code_hash = :chash "
                    "      AND consumed_at IS NULL "
                    "      AND expires_at > NOW() "
                    "    ORDER BY created_at DESC LIMIT 1"
                    ") "
                    "AND consumed_at IS NULL "
                    "AND expires_at > NOW() "
                    "RETURNING id"
                ),
                {
                    "cid": ctx.company_id,
                    "email": norm_email,
                    "chash": code_hash,
                },
            ).first()

        if consumed is None:
            raise AuthenticationError("Invalid or expired verification code")

        return {
            "customer_token": create_customer_portal_token(ctx.slug, norm_email),
            "email": norm_email,
            "company_slug": ctx.slug,
        }

    def list_orders(self, ctx: CompanyContext, customer_email: str) -> list[dict[str, Any]]:
        with company_session(ctx) as conn:
            order_rows = (
                conn.execute(
                    text(
                        "SELECT o.id, o.branch_id, b.name AS branch_name, o.order_number, "
                        "o.customer_email, o.customer_name, o.status, o.payment_status, "
                        "o.total_cents, o.commission_cents, o.refunded_cents, o.currency, "
                        "o.notes, o.created_at, o.updated_at "
                        "FROM orders o "
                        "JOIN branches b ON b.id = o.branch_id "
                        "WHERE lower(o.customer_email) = lower(:email) "
                        "ORDER BY o.created_at DESC LIMIT 50"
                    ),
                    {"email": customer_email},
                )
                .mappings()
                .all()
            )
            if not order_rows:
                return []

            order_ids = [r["id"] for r in order_rows]

            item_rows = (
                conn.execute(
                    text(
                        "SELECT id, order_id, product_id, product_name, sku, quantity, "
                        "unit_price_cents "
                        "FROM order_items "
                        "WHERE order_id IN :oids "
                        "ORDER BY id ASC"
                    ).bindparams(bindparam("oids", expanding=True)),
                    {"oids": order_ids},
                )
                .mappings()
                .all()
            )

            refund_rows = (
                conn.execute(
                    text(
                        "SELECT id, order_id, branch_id, amount_cents, "
                        "commission_reversal_cents, reason, restock_items, "
                        "refunded_by_email, created_at "
                        "FROM order_refunds "
                        "WHERE order_id IN :oids "
                        "ORDER BY created_at DESC"
                    ).bindparams(bindparam("oids", expanding=True)),
                    {"oids": order_ids},
                )
                .mappings()
                .all()
            )

        items_by_order: dict[str, list[dict[str, Any]]] = {}
        for item in item_rows:
            oid_str = str(item["order_id"])
            items_by_order.setdefault(oid_str, []).append(
                {
                    "id": str(item["id"]),
                    "product_id": str(item["product_id"]) if item["product_id"] else None,
                    "product_name": str(item["product_name"]),
                    "sku": str(item["sku"]),
                    "quantity": int(item["quantity"]),
                    "unit_price_cents": int(item["unit_price_cents"]),
                }
            )

        refunds_by_order: dict[str, list[dict[str, Any]]] = {}
        for ref in refund_rows:
            oid_str = str(ref["order_id"])
            refunds_by_order.setdefault(oid_str, []).append(
                {
                    "id": str(ref["id"]),
                    "order_id": oid_str,
                    "branch_id": str(ref["branch_id"]),
                    "amount_cents": int(ref["amount_cents"]),
                    "commission_reversal_cents": int(ref["commission_reversal_cents"]),
                    "reason": str(ref["reason"]),
                    "restock_items": bool(ref["restock_items"]),
                    "refunded_by_email": str(ref["refunded_by_email"]),
                    "created_at": ref["created_at"].isoformat(),
                }
            )

        result: list[dict[str, Any]] = []
        for row in order_rows:
            oid_str = str(row["id"])
            result.append(
                {
                    "id": oid_str,
                    "branch_id": str(row["branch_id"]),
                    "branch_name": str(row["branch_name"]),
                    "order_number": str(row["order_number"]),
                    "customer_email": str(row["customer_email"]),
                    "customer_name": str(row["customer_name"]),
                    "status": str(row["status"]),
                    "payment_status": str(row["payment_status"]),
                    "total_cents": int(row["total_cents"]),
                    "commission_cents": int(row["commission_cents"]),
                    "refunded_cents": int(row["refunded_cents"]),
                    "currency": str(row["currency"]),
                    "notes": str(row["notes"]),
                    "created_at": row["created_at"].isoformat(),
                    "updated_at": row["updated_at"].isoformat(),
                    "items": items_by_order.get(oid_str, []),
                    "refunds": refunds_by_order.get(oid_str, []),
                }
            )
        return result

    def list_lookups(self, ctx: CompanyContext, customer_email: str) -> list[dict[str, Any]]:
        with company_session(ctx) as conn:
            rows = (
                conn.execute(
                    text(
                        "SELECT lo.id, lo.record_code, lr.category, lr.subject_name, "
                        "lr.status_badge, lr.summary, lr.details_json, lo.fee_cents, "
                        "lo.unlocked_at, lo.created_at "
                        "FROM lookup_orders lo "
                        "JOIN lookup_records lr ON lr.record_code = lo.record_code "
                        "WHERE lower(lo.requester_email) = lower(:email) "
                        "  AND lo.payment_status = 'paid' "
                        "ORDER BY lo.created_at DESC LIMIT 50"
                    ),
                    {"email": customer_email},
                )
                .mappings()
                .all()
            )

        results: list[dict[str, Any]] = []
        for row in rows:
            raw_details = row["details_json"]
            if isinstance(raw_details, dict):
                details: dict[str, Any] = raw_details
            elif isinstance(raw_details, str):
                details = json.loads(raw_details)
            else:
                details = {}

            results.append(
                {
                    "id": str(row["id"]),
                    "record_code": str(row["record_code"]),
                    "category": str(row["category"]),
                    "subject_name": str(row["subject_name"]),
                    "status_badge": str(row["status_badge"]),
                    "summary": str(row["summary"]),
                    "details": details,
                    "fee_cents": int(row["fee_cents"]),
                    "unlocked_at": (
                        row["unlocked_at"].isoformat() if row["unlocked_at"] is not None else None
                    ),
                    "created_at": row["created_at"].isoformat(),
                }
            )
        return results


@router.post("/request-code")
def request_customer_otp(
    body: CustomerOtpRequest,
    ctx: CompanyContext = Depends(get_company_context),
    mail: SmtpMailAdapter = Depends(get_mail_adapter),
) -> dict[str, Any]:
    try:
        return SqlAlchemyCustomerPortalRepository().request_code(ctx, body.email, mail=mail)
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.post("/verify")
def verify_customer_otp(
    body: CustomerOtpVerifyRequest,
    ctx: CompanyContext = Depends(get_company_context),
) -> dict[str, Any]:
    try:
        return SqlAlchemyCustomerPortalRepository().verify_code(ctx, body.email, body.code)
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.get("/orders")
def list_customer_orders(
    ctx: CompanyContext = Depends(get_company_context),
    customer_email: str = Depends(require_customer_email),
) -> list[dict[str, Any]]:
    try:
        return SqlAlchemyCustomerPortalRepository().list_orders(ctx, customer_email)
    except DomainError as exc:
        raise_http_from_domain(exc)


@router.get("/lookups")
def list_customer_lookups(
    ctx: CompanyContext = Depends(get_company_context),
    customer_email: str = Depends(require_customer_email),
) -> list[dict[str, Any]]:
    try:
        return SqlAlchemyCustomerPortalRepository().list_lookups(ctx, customer_email)
    except DomainError as exc:
        raise_http_from_domain(exc)
