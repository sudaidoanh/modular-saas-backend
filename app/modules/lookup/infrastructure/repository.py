from __future__ import annotations

import json
from contextlib import nullcontext
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.sql.elements import ColumnElement

from app.modules.lookup.infrastructure.models import LookupOrderModel, LookupRecordModel
from app.shared_kernel.domain.constants import PaymentEventType, PaymentStatus
from app.shared_kernel.domain.exceptions import (
    ConflictError,
    NotFoundError,
    ValidationError,
)
from app.shared_kernel.domain.ports import TransactionHandle
from app.shared_kernel.domain.rules import (
    LOOKUP_TRANSLATION_FIELDS,
    normalize_translations,
    parse_translations_json,
)
from app.shared_kernel.domain.value_objects import CompanyContext
from app.shared_kernel.infrastructure.cache.cache_service import cache_service
from app.shared_kernel.infrastructure.db.orm import orm_session
from app.shared_kernel.infrastructure.db.pg_introspection import table_exists
from app.shared_kernel.infrastructure.db.session import (
    company_read_only_session,
    company_session,
    narrow_connection,
)


class SqlAlchemyLookupRepository:
    @staticmethod
    def _parse_details(raw_details: Any) -> dict[str, Any]:
        if isinstance(raw_details, dict):
            return raw_details
        if isinstance(raw_details, str):
            loaded = json.loads(raw_details)
            return loaded if isinstance(loaded, dict) else {}
        return {}

    @staticmethod
    def _serialize_public_preview(model: LookupRecordModel) -> dict[str, Any]:
        return {
            "record_code": str(model.record_code),
            "category": str(model.category),
            "subject_name": str(model.subject_name),
            "status_badge": str(model.status_badge),
            "summary": str(model.summary or ""),
            "description": str(model.description or ""),
            "query_fee_cents": int(model.query_fee_cents),
            "translations": parse_translations_json(model.translations_json),
        }

    @classmethod
    def _serialize_admin_record(cls, model: LookupRecordModel) -> dict[str, Any]:
        return {
            "id": str(model.id),
            "record_code": str(model.record_code),
            "category": str(model.category),
            "subject_name": str(model.subject_name),
            "status_badge": str(model.status_badge),
            "summary": str(model.summary),
            "description": str(model.description or ""),
            "details": cls._parse_details(model.details_json),
            "translations": parse_translations_json(model.translations_json),
            "query_fee_cents": int(model.query_fee_cents),
            "version_lock": int(model.version_lock),
            "created_at": model.created_at.isoformat(),
        }

    @staticmethod
    def _build_lookup_conditions(q: str | None, category: str | None) -> list[ColumnElement[bool]]:
        conditions: list[ColumnElement[bool]] = []
        clean_cat = category.strip() if category else ""
        if clean_cat:
            conditions.append(func.lower(LookupRecordModel.category) == clean_cat.lower())
        clean_q = q.strip() if q else ""
        if clean_q:
            pattern = f"%{clean_q}%"
            conditions.append(
                or_(
                    LookupRecordModel.record_code.ilike(pattern),
                    LookupRecordModel.subject_name.ilike(pattern),
                    LookupRecordModel.summary.ilike(pattern),
                )
            )
        return conditions

    def list_public_previews(
        self,
        ctx: CompanyContext,
        *,
        conn: TransactionHandle | None = None,
    ) -> list[dict[str, Any]]:
        narrowed = narrow_connection(conn)
        cm = nullcontext(narrowed) if narrowed is not None else company_read_only_session(ctx)
        with cm as active_conn:
            if not table_exists(active_conn, ctx.schema_name, "lookup_records"):
                return []
            models = (
                orm_session(active_conn)
                .scalars(select(LookupRecordModel).order_by(LookupRecordModel.created_at.desc()))
                .all()
            )
            return [self._serialize_public_preview(m) for m in models]

    def list_public_previews_paginated(
        self,
        ctx: CompanyContext,
        *,
        q: str | None = None,
        category: str | None = None,
        page: int = 1,
        page_size: int = 20,
        conn: TransactionHandle | None = None,
    ) -> tuple[list[dict[str, Any]], int]:
        conditions = self._build_lookup_conditions(q, category)
        offset = (page - 1) * page_size
        narrowed = narrow_connection(conn)
        cm = nullcontext(narrowed) if narrowed is not None else company_read_only_session(ctx)
        with cm as active_conn:
            if not table_exists(active_conn, ctx.schema_name, "lookup_records"):
                return [], 0
            db = orm_session(active_conn)
            total_count = int(
                db.scalar(select(func.count()).select_from(LookupRecordModel).where(*conditions))
                or 0
            )
            models = db.scalars(
                select(LookupRecordModel)
                .where(*conditions)
                .order_by(LookupRecordModel.created_at.desc(), LookupRecordModel.id.asc())
                .limit(page_size)
                .offset(offset)
            ).all()
            return [self._serialize_public_preview(m) for m in models], total_count

    def get_admin_record(self, ctx: CompanyContext, record_id: UUID) -> dict[str, Any]:
        with company_read_only_session(ctx) as conn:
            model = orm_session(conn).scalar(
                select(LookupRecordModel).where(LookupRecordModel.id == record_id)
            )
            if model is None:
                raise NotFoundError("Lookup record not found")
            return self._serialize_admin_record(model)

    def list_admin_records(self, ctx: CompanyContext) -> list[dict[str, Any]]:
        with company_read_only_session(ctx) as conn:
            models = (
                orm_session(conn)
                .scalars(select(LookupRecordModel).order_by(LookupRecordModel.created_at.desc()))
                .all()
            )
            return [self._serialize_admin_record(m) for m in models]

    def list_admin_records_paginated(
        self,
        ctx: CompanyContext,
        *,
        q: str | None = None,
        category: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        conditions = self._build_lookup_conditions(q, category)
        offset = (page - 1) * page_size
        with company_read_only_session(ctx) as conn:
            db = orm_session(conn)
            total_count = int(
                db.scalar(select(func.count()).select_from(LookupRecordModel).where(*conditions))
                or 0
            )
            models = db.scalars(
                select(LookupRecordModel)
                .where(*conditions)
                .order_by(LookupRecordModel.created_at.desc(), LookupRecordModel.id.asc())
                .limit(page_size)
                .offset(offset)
            ).all()
            return [self._serialize_admin_record(m) for m in models], total_count

    def create_record(self, ctx: CompanyContext, data: dict[str, Any]) -> dict[str, Any]:
        rid = uuid4()
        clean_desc = str(data.get("description", ""))
        normalized_translations = normalize_translations(
            data.get("translations"), LOOKUP_TRANSLATION_FIELDS
        )
        raw_details = data.get("details", {})
        details_payload: dict[str, Any] = raw_details if isinstance(raw_details, dict) else {}
        try:
            with company_session(ctx) as conn:
                db = orm_session(conn)
                db.add(
                    LookupRecordModel(
                        id=rid,
                        company_id=ctx.company_id,
                        record_code=str(data["record_code"]).strip().upper(),
                        category=str(data["category"]).strip(),
                        subject_name=str(data["subject_name"]).strip(),
                        status_badge=str(data.get("status_badge", "verified")),
                        summary=str(data.get("summary", "")),
                        description=clean_desc,
                        details_json=details_payload,
                        translations_json=normalized_translations,
                        query_fee_cents=int(data.get("query_fee_cents", 250)),
                    )
                )
                db.flush()
        except IntegrityError as exc:
            raise ConflictError(f"Lookup record '{data['record_code']}' already exists") from exc
        cache_service.delete_pattern("public_portal", f"{ctx.company_id}:*")
        return {
            **data,
            "id": str(rid),
            "description": clean_desc,
            "translations": normalized_translations,
            "version_lock": 1,
        }

    def update_record(
        self, ctx: CompanyContext, record_id: UUID, data: dict[str, Any]
    ) -> dict[str, Any]:
        with company_session(ctx) as conn:
            db = orm_session(conn)
            existing = db.scalar(select(LookupRecordModel).where(LookupRecordModel.id == record_id))
            if existing is None:
                raise NotFoundError("Lookup record not found")

            values: dict[str, Any] = {}

            if data.get("category") is not None:
                clean_cat = str(data["category"]).strip()
                if len(clean_cat) < 2 or len(clean_cat) > 64:
                    raise ValidationError("Lookup category must be between 2 and 64 characters")
                values["category"] = clean_cat

            if data.get("subject_name") is not None:
                clean_subj = str(data["subject_name"]).strip()
                if len(clean_subj) < 2 or len(clean_subj) > 160:
                    raise ValidationError(
                        "Lookup subject_name must be between 2 and 160 characters"
                    )
                values["subject_name"] = clean_subj

            if data.get("status_badge") is not None:
                clean_badge = str(data["status_badge"]).strip()
                if not clean_badge or len(clean_badge) > 40:
                    raise ValidationError("Lookup status_badge must be between 1 and 40 characters")
                values["status_badge"] = clean_badge

            if data.get("summary") is not None:
                values["summary"] = str(data["summary"])

            if data.get("description") is not None:
                values["description"] = str(data["description"])

            if data.get("details") is not None:
                raw_details = data["details"]
                values["details_json"] = raw_details if isinstance(raw_details, dict) else {}

            if "translations" in data and data["translations"] is not None:
                values["translations_json"] = normalize_translations(
                    data["translations"], LOOKUP_TRANSLATION_FIELDS
                )

            if data.get("query_fee_cents") is not None:
                fee = int(data["query_fee_cents"])
                if fee < 0:
                    raise ValidationError("query_fee_cents must be >= 0")
                values["query_fee_cents"] = fee

            expected_version = data.get("version_lock")
            if not values:
                if expected_version is not None and int(existing.version_lock) != int(
                    expected_version
                ):
                    raise ConflictError(
                        f"Stale record version: expected v{expected_version}, "
                        f"current v{int(existing.version_lock)} — reload and retry"
                    )
                return self._serialize_admin_record(existing)

            values["version_lock"] = LookupRecordModel.version_lock + 1
            upd_stmt = update(LookupRecordModel).where(LookupRecordModel.id == record_id)
            if expected_version is not None:
                upd_stmt = upd_stmt.where(LookupRecordModel.version_lock == int(expected_version))
            updated = db.scalar(
                upd_stmt.values(**values).returning(LookupRecordModel),
                execution_options={"populate_existing": True},
            )
            if updated is None:
                cur_ver = db.scalar(
                    select(LookupRecordModel.version_lock).where(LookupRecordModel.id == record_id)
                )
                if cur_ver is not None:
                    raise ConflictError(
                        f"Stale record version: expected v{expected_version}, "
                        f"current v{int(cur_ver)} — reload and retry"
                    )
                raise NotFoundError("Lookup record not found")
            result = self._serialize_admin_record(updated)
        cache_service.delete_pattern("public_portal", f"{ctx.company_id}:*")
        return result

    def delete_record(self, ctx: CompanyContext, record_id: UUID) -> None:
        try:
            with company_session(ctx) as conn:
                deleted = orm_session(conn).scalar(
                    delete(LookupRecordModel)
                    .where(LookupRecordModel.id == record_id)
                    .returning(LookupRecordModel.id)
                )
                if deleted is None:
                    raise NotFoundError("Lookup record not found")
        except IntegrityError as exc:
            raise ConflictError(
                "Cannot delete lookup record that has existing lookup orders"
            ) from exc
        cache_service.delete_pattern("public_portal", f"{ctx.company_id}:*")

    def create_paid_lookup_order(
        self, ctx: CompanyContext, record_code: str, requester_email: str
    ) -> dict[str, Any]:
        order_id = uuid4()
        intent_id = f"pi_lookup_{str(uuid4())[:12]}"
        with company_session(ctx) as conn:
            db = orm_session(conn)
            rec = db.scalar(
                select(LookupRecordModel).where(
                    func.upper(LookupRecordModel.record_code) == record_code.strip().upper()
                )
            )
            if rec is None:
                raise NotFoundError(f"Lookup record '{record_code}' not found")
            db.add(
                LookupOrderModel(
                    id=order_id,
                    company_id=ctx.company_id,
                    record_code=rec.record_code,
                    requester_email=requester_email.strip(),
                    fee_cents=int(rec.query_fee_cents),
                    payment_status=PaymentStatus.UNPAID.value,
                    intent_id=intent_id,
                )
            )
            db.flush()
            return {
                "lookup_order_id": str(order_id),
                "record_code": str(rec.record_code),
                "subject_name": str(rec.subject_name),
                "fee_cents": int(rec.query_fee_cents),
                "intent_id": intent_id,
                "payment_status": PaymentStatus.UNPAID.value,
            }

    def unlock_lookup_order_from_webhook(
        self,
        ctx: CompanyContext,
        lookup_order_id: UUID,
        *,
        event_type: str = PaymentEventType.SUCCEEDED.value,
        conn: TransactionHandle | None = None,
    ) -> dict[str, Any]:
        narrowed = narrow_connection(conn)
        cm = nullcontext(narrowed) if narrowed is not None else company_session(ctx)
        with cm as active_conn:
            db = orm_session(active_conn)
            order = db.scalar(
                select(LookupOrderModel)
                .where(LookupOrderModel.id == lookup_order_id)
                .with_for_update()
            )
            if order is None:
                raise NotFoundError("Lookup order not found")

            fee = int(order.fee_cents)
            new_st = (
                PaymentStatus.PAID.value
                if event_type == PaymentEventType.SUCCEEDED.value
                else PaymentStatus.FAILED.value
            )
            if new_st == PaymentStatus.PAID.value:
                db.execute(
                    update(LookupOrderModel)
                    .where(LookupOrderModel.id == lookup_order_id)
                    .values(payment_status=new_st, unlocked_at=func.now())
                )
            else:
                db.execute(
                    update(LookupOrderModel)
                    .where(LookupOrderModel.id == lookup_order_id)
                    .values(payment_status=new_st)
                )

            rec = db.scalar(
                select(LookupRecordModel).where(LookupRecordModel.record_code == order.record_code)
            )
            unlocked_record: dict[str, Any] | None = None
            if rec is not None and new_st == PaymentStatus.PAID.value:
                unlocked_record = {
                    "record_code": str(rec.record_code),
                    "category": str(rec.category),
                    "subject_name": str(rec.subject_name),
                    "status_badge": str(rec.status_badge),
                    "summary": str(rec.summary),
                    "details_json": self._parse_details(rec.details_json),
                }
            return {
                "lookup_order_id": str(lookup_order_id),
                "record_code": str(order.record_code),
                "requester_email": str(order.requester_email),
                "fee_cents": fee,
                "payment_status": new_st,
                "unlocked_record": unlocked_record,
            }

    def list_customer_lookup_orders_paginated(
        self,
        ctx: CompanyContext,
        *,
        requester_email: str,
        page: int = 1,
        page_size: int = 50,
        conn: TransactionHandle | None = None,
    ) -> tuple[list[dict[str, Any]], int]:
        offset = (page - 1) * page_size
        narrowed = narrow_connection(conn)
        cm = nullcontext(narrowed) if narrowed is not None else company_read_only_session(ctx)
        with cm as active_conn:
            if not table_exists(active_conn, ctx.schema_name, "lookup_orders") or not table_exists(
                active_conn, ctx.schema_name, "lookup_records"
            ):
                return [], 0
            db = orm_session(active_conn)
            email_lower = requester_email.lower()
            total_count = int(
                db.scalar(
                    select(func.count())
                    .select_from(LookupOrderModel)
                    .where(
                        func.lower(LookupOrderModel.requester_email) == email_lower,
                        LookupOrderModel.payment_status == PaymentStatus.PAID.value,
                    )
                )
                or 0
            )
            rows = (
                db.execute(
                    select(
                        LookupOrderModel.id,
                        LookupOrderModel.record_code,
                        LookupRecordModel.category,
                        LookupRecordModel.subject_name,
                        LookupRecordModel.status_badge,
                        LookupRecordModel.summary,
                        LookupRecordModel.details_json,
                        LookupOrderModel.fee_cents,
                        LookupOrderModel.unlocked_at,
                        LookupOrderModel.created_at,
                    )
                    .join(
                        LookupRecordModel,
                        LookupRecordModel.record_code == LookupOrderModel.record_code,
                    )
                    .where(
                        func.lower(LookupOrderModel.requester_email) == email_lower,
                        LookupOrderModel.payment_status == PaymentStatus.PAID.value,
                    )
                    .order_by(LookupOrderModel.created_at.desc(), LookupOrderModel.id.asc())
                    .limit(page_size)
                    .offset(offset)
                )
                .mappings()
                .all()
            )
            results: list[dict[str, Any]] = []
            for row in rows:
                results.append(
                    {
                        "id": str(row["id"]),
                        "record_code": str(row["record_code"]),
                        "category": str(row["category"]),
                        "subject_name": str(row["subject_name"]),
                        "status_badge": str(row["status_badge"]),
                        "summary": str(row["summary"]),
                        "details": self._parse_details(row["details_json"]),
                        "fee_cents": int(row["fee_cents"]),
                        "unlocked_at": (
                            row["unlocked_at"].isoformat()
                            if row["unlocked_at"] is not None
                            else None
                        ),
                        "created_at": row["created_at"].isoformat(),
                    }
                )
            return results, total_count

    def count_records(
        self,
        ctx: CompanyContext,
        *,
        conn: TransactionHandle | None = None,
    ) -> int:
        narrowed = narrow_connection(conn)
        cm = nullcontext(narrowed) if narrowed is not None else company_read_only_session(ctx)
        with cm as active_conn:
            if not table_exists(active_conn, ctx.schema_name, "lookup_records"):
                return 0
            return int(
                orm_session(active_conn).scalar(select(func.count()).select_from(LookupRecordModel))
                or 0
            )
