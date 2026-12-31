from __future__ import annotations

import json
from contextlib import nullcontext
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Connection, RowMapping, text
from sqlalchemy.exc import IntegrityError

from app.shared_kernel.domain.constants import PaymentEventType, PaymentStatus
from app.shared_kernel.domain.exceptions import (
    ConflictError,
    NotFoundError,
    ValidationError,
)
from app.shared_kernel.domain.rules import (
    LOOKUP_TRANSLATION_FIELDS,
    normalize_translations,
    parse_translations_json,
)
from app.shared_kernel.domain.value_objects import CompanyContext
from app.shared_kernel.infrastructure.db.pg_introspection import table_exists
from app.shared_kernel.infrastructure.db.session import company_session


class SqlAlchemyLookupRepository:
    @staticmethod
    def _serialize_public_preview(row: RowMapping) -> dict[str, Any]:
        return {
            "record_code": str(row["record_code"]),
            "category": str(row["category"]),
            "subject_name": str(row["subject_name"]),
            "status_badge": str(row["status_badge"]),
            "summary": str(row["summary"] or ""),
            "description": str(row["description"] or ""),
            "query_fee_cents": int(row["query_fee_cents"]),
            "translations": parse_translations_json(row["translations_json"]),
        }

    @staticmethod
    def _serialize_admin_record(row: RowMapping) -> dict[str, Any]:
        raw_details = row["details_json"]
        if isinstance(raw_details, dict):
            details = raw_details
        elif isinstance(raw_details, str):
            details = json.loads(raw_details)
        else:
            details = {}
        return {
            "id": str(row["id"]),
            "record_code": str(row["record_code"]),
            "category": str(row["category"]),
            "subject_name": str(row["subject_name"]),
            "status_badge": str(row["status_badge"]),
            "summary": str(row["summary"]),
            "description": str(row["description"] or ""),
            "details": details,
            "translations": parse_translations_json(row["translations_json"]),
            "query_fee_cents": int(row["query_fee_cents"]),
            "version_lock": int(row["version_lock"]),
            "created_at": row["created_at"].isoformat(),
        }

    def list_public_previews(
        self,
        ctx: CompanyContext,
        *,
        conn: Connection | None = None,
    ) -> list[dict[str, Any]]:
        cm = nullcontext(conn) if conn is not None else company_session(ctx)
        with cm as active_conn:
            if not table_exists(active_conn, ctx.schema_name, "lookup_records"):
                return []
            rows = (
                active_conn.execute(
                    text(
                        "SELECT record_code, category, subject_name, status_badge, summary, "
                        "description, translations_json, query_fee_cents "
                        "FROM lookup_records ORDER BY created_at DESC"
                    )
                )
                .mappings()
                .all()
            )
            return [self._serialize_public_preview(r) for r in rows]

    @staticmethod
    def _build_lookup_filters(q: str | None, category: str | None) -> tuple[str, dict[str, Any]]:
        where_clauses = ["1=1"]
        params: dict[str, Any] = {}
        clean_cat = category.strip() if category else ""
        if clean_cat:
            where_clauses.append("lower(category) = lower(:cat_val)")
            params["cat_val"] = clean_cat
        clean_q = q.strip() if q else ""
        if clean_q:
            pattern = f"%{clean_q}%"
            where_clauses.append(
                "(record_code ILIKE :q_code OR subject_name ILIKE :q_subj OR summary ILIKE :q_sum)"
            )
            params["q_code"] = pattern
            params["q_subj"] = pattern
            params["q_sum"] = pattern
        return "WHERE " + " AND ".join(where_clauses), params

    def list_public_previews_paginated(
        self,
        ctx: CompanyContext,
        *,
        q: str | None = None,
        category: str | None = None,
        page: int = 1,
        page_size: int = 20,
        conn: Connection | None = None,
    ) -> tuple[list[dict[str, Any]], int]:
        where_sql, params = self._build_lookup_filters(q, category)
        offset = (page - 1) * page_size
        cm = nullcontext(conn) if conn is not None else company_session(ctx)
        with cm as active_conn:
            if not table_exists(active_conn, ctx.schema_name, "lookup_records"):
                return [], 0
            total_count = int(
                active_conn.execute(
                    text(f"SELECT COUNT(*) FROM lookup_records {where_sql}"), params
                ).scalar_one()
            )
            rows = (
                active_conn.execute(
                    text(
                        "SELECT record_code, category, subject_name, status_badge, summary, "
                        "description, translations_json, query_fee_cents "
                        f"FROM lookup_records {where_sql} "
                        "ORDER BY created_at DESC, id ASC LIMIT :limit_val OFFSET :offset_val"
                    ),
                    {**params, "limit_val": page_size, "offset_val": offset},
                )
                .mappings()
                .all()
            )
            return [self._serialize_public_preview(r) for r in rows], total_count

    def get_admin_record(self, ctx: CompanyContext, record_id: UUID) -> dict[str, Any]:
        with company_session(ctx) as conn:
            row = (
                conn.execute(
                    text(
                        "SELECT id, record_code, category, subject_name, status_badge, summary, "
                        "description, details_json, translations_json, query_fee_cents, "
                        "version_lock, created_at "
                        "FROM lookup_records WHERE id = :rec_id"
                    ),
                    {"rec_id": record_id},
                )
                .mappings()
                .first()
            )
            if not row:
                raise NotFoundError("Lookup record not found")
            return self._serialize_admin_record(row)

    def list_admin_records(self, ctx: CompanyContext) -> list[dict[str, Any]]:
        with company_session(ctx) as conn:
            rows = (
                conn.execute(
                    text(
                        "SELECT id, record_code, category, subject_name, status_badge, summary, "
                        "description, details_json, translations_json, query_fee_cents, "
                        "version_lock, created_at "
                        "FROM lookup_records ORDER BY created_at DESC"
                    )
                )
                .mappings()
                .all()
            )
            return [self._serialize_admin_record(r) for r in rows]

    def list_admin_records_paginated(
        self,
        ctx: CompanyContext,
        *,
        q: str | None = None,
        category: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        where_sql, params = self._build_lookup_filters(q, category)
        offset = (page - 1) * page_size
        with company_session(ctx) as conn:
            total_count = int(
                conn.execute(
                    text(f"SELECT COUNT(*) FROM lookup_records {where_sql}"), params
                ).scalar_one()
            )
            rows = (
                conn.execute(
                    text(
                        "SELECT id, record_code, category, subject_name, status_badge, summary, "
                        "description, details_json, translations_json, query_fee_cents, "
                        "version_lock, created_at "
                        f"FROM lookup_records {where_sql} "
                        "ORDER BY created_at DESC, id ASC LIMIT :limit_val OFFSET :offset_val"
                    ),
                    {**params, "limit_val": page_size, "offset_val": offset},
                )
                .mappings()
                .all()
            )
            return [self._serialize_admin_record(r) for r in rows], total_count

    def create_record(self, ctx: CompanyContext, data: dict[str, Any]) -> dict[str, Any]:
        rid = uuid4()
        clean_desc = str(data.get("description", ""))
        normalized_translations = normalize_translations(
            data.get("translations"), LOOKUP_TRANSLATION_FIELDS
        )
        try:
            with company_session(ctx) as conn:
                conn.execute(
                    text(
                        "INSERT INTO lookup_records (id, company_id, record_code, category, "
                        "subject_name, status_badge, summary, description, details_json, "
                        "translations_json, query_fee_cents) "
                        "VALUES (:id, :cid, :code, :cat, :subj, :badge, :sum, :desc, "
                        "CAST(:det AS jsonb), CAST(:trans AS jsonb), :fee)"
                    ),
                    {
                        "id": rid,
                        "cid": ctx.company_id,
                        "code": str(data["record_code"]).strip().upper(),
                        "cat": str(data["category"]).strip(),
                        "subj": str(data["subject_name"]).strip(),
                        "badge": str(data.get("status_badge", "verified")),
                        "sum": str(data.get("summary", "")),
                        "desc": clean_desc,
                        "det": json.dumps(data.get("details", {})),
                        "trans": json.dumps(normalized_translations),
                        "fee": int(data.get("query_fee_cents", 250)),
                    },
                )
        except IntegrityError as exc:
            raise ConflictError(f"Lookup record '{data['record_code']}' already exists") from exc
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
            existing = (
                conn.execute(
                    text(
                        "SELECT id, record_code, category, subject_name, status_badge, summary, "
                        "description, details_json, translations_json, query_fee_cents, "
                        "version_lock, created_at "
                        "FROM lookup_records WHERE id = :rec_id"
                    ),
                    {"rec_id": record_id},
                )
                .mappings()
                .first()
            )
            if not existing:
                raise NotFoundError("Lookup record not found")

            set_clauses: list[str] = []
            params: dict[str, Any] = {"rec_id": record_id}

            if data.get("category") is not None:
                clean_cat = str(data["category"]).strip()
                if len(clean_cat) < 2 or len(clean_cat) > 64:
                    raise ValidationError("Lookup category must be between 2 and 64 characters")
                set_clauses.append("category = :cat_val")
                params["cat_val"] = clean_cat

            if data.get("subject_name") is not None:
                clean_subj = str(data["subject_name"]).strip()
                if len(clean_subj) < 2 or len(clean_subj) > 160:
                    raise ValidationError(
                        "Lookup subject_name must be between 2 and 160 characters"
                    )
                set_clauses.append("subject_name = :subj_val")
                params["subj_val"] = clean_subj

            if data.get("status_badge") is not None:
                clean_badge = str(data["status_badge"]).strip()
                if not clean_badge or len(clean_badge) > 40:
                    raise ValidationError("Lookup status_badge must be between 1 and 40 characters")
                set_clauses.append("status_badge = :badge_val")
                params["badge_val"] = clean_badge

            if data.get("summary") is not None:
                set_clauses.append("summary = :sum_val")
                params["sum_val"] = str(data["summary"])

            if data.get("description") is not None:
                set_clauses.append("description = :desc_val")
                params["desc_val"] = str(data["description"])

            if data.get("details") is not None:
                set_clauses.append("details_json = CAST(:det_val AS jsonb)")
                params["det_val"] = json.dumps(data["details"])

            if "translations" in data and data["translations"] is not None:
                norm_trans = normalize_translations(data["translations"], LOOKUP_TRANSLATION_FIELDS)
                set_clauses.append("translations_json = CAST(:trans_val AS jsonb)")
                params["trans_val"] = json.dumps(norm_trans)

            if data.get("query_fee_cents") is not None:
                fee = int(data["query_fee_cents"])
                if fee < 0:
                    raise ValidationError("query_fee_cents must be >= 0")
                set_clauses.append("query_fee_cents = :fee_val")
                params["fee_val"] = fee

            expected_version = data.get("version_lock")
            if not set_clauses:
                if expected_version is not None and int(existing["version_lock"]) != int(
                    expected_version
                ):
                    raise ConflictError(
                        f"Stale record version: expected v{expected_version}, "
                        f"current v{int(existing['version_lock'])} — reload and retry"
                    )
                return self._serialize_admin_record(existing)

            set_clauses.append("version_lock = version_lock + 1")
            where_sql = "WHERE id = :rec_id"
            if expected_version is not None:
                where_sql += " AND version_lock = :expected_version"
                params["expected_version"] = int(expected_version)

            updated = (
                conn.execute(
                    text(
                        f"UPDATE lookup_records SET {', '.join(set_clauses)} "
                        f"{where_sql} "
                        "RETURNING id, record_code, category, subject_name, status_badge, "
                        "summary, description, details_json, translations_json, query_fee_cents, "
                        "version_lock, created_at"
                    ),
                    params,
                )
                .mappings()
                .first()
            )
            if not updated:
                cur = (
                    conn.execute(
                        text("SELECT version_lock FROM lookup_records WHERE id = :rec_id"),
                        {"rec_id": record_id},
                    )
                    .mappings()
                    .first()
                )
                if cur:
                    raise ConflictError(
                        f"Stale record version: expected v{expected_version}, "
                        f"current v{int(cur['version_lock'])} — reload and retry"
                    )
                raise NotFoundError("Lookup record not found")
            return self._serialize_admin_record(updated)

    def delete_record(self, ctx: CompanyContext, record_id: UUID) -> None:
        try:
            with company_session(ctx) as conn:
                res = conn.execute(
                    text("DELETE FROM lookup_records WHERE id = :rec_id"),
                    {"rec_id": record_id},
                )
                if res.rowcount == 0:
                    raise NotFoundError("Lookup record not found")
        except IntegrityError as exc:
            raise ConflictError(
                "Cannot delete lookup record that has existing lookup orders"
            ) from exc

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

    def unlock_lookup_order_from_webhook(
        self,
        ctx: CompanyContext,
        lookup_order_id: UUID,
        *,
        event_type: str = PaymentEventType.SUCCEEDED.value,
        conn: Connection | None = None,
    ) -> dict[str, Any]:
        def _unlock(active_conn: Connection) -> dict[str, Any]:
            row = (
                active_conn.execute(
                    text(
                        "SELECT id, record_code, requester_email, fee_cents "
                        "FROM lookup_orders WHERE id = :id FOR UPDATE"
                    ),
                    {"id": lookup_order_id},
                )
                .mappings()
                .first()
            )
            if not row:
                raise NotFoundError("Lookup order not found")

            fee = int(row["fee_cents"])
            new_st = (
                PaymentStatus.PAID.value
                if event_type == PaymentEventType.SUCCEEDED.value
                else PaymentStatus.FAILED.value
            )
            if new_st == PaymentStatus.PAID.value:
                active_conn.execute(
                    text(
                        "UPDATE lookup_orders SET payment_status = :st, unlocked_at = NOW() "
                        "WHERE id = :id"
                    ),
                    {"st": new_st, "id": lookup_order_id},
                )
            else:
                active_conn.execute(
                    text("UPDATE lookup_orders SET payment_status = :st WHERE id = :id"),
                    {"st": new_st, "id": lookup_order_id},
                )

            record = (
                active_conn.execute(
                    text(
                        "SELECT record_code, category, subject_name, status_badge, summary, "
                        "details_json FROM lookup_records WHERE record_code = :code"
                    ),
                    {"code": row["record_code"]},
                )
                .mappings()
                .first()
            )
            return {
                "lookup_order_id": str(lookup_order_id),
                "record_code": str(row["record_code"]),
                "requester_email": str(row["requester_email"]),
                "fee_cents": fee,
                "payment_status": new_st,
                "unlocked_record": (
                    dict(record) if (record and new_st == PaymentStatus.PAID.value) else None
                ),
            }

        if conn is not None:
            return _unlock(conn)
        with company_session(ctx) as session_conn:
            return _unlock(session_conn)

    def list_customer_lookup_orders_paginated(
        self,
        ctx: CompanyContext,
        *,
        requester_email: str,
        page: int = 1,
        page_size: int = 50,
        conn: Connection | None = None,
    ) -> tuple[list[dict[str, Any]], int]:
        offset = (page - 1) * page_size

        def _query(active_conn: Connection) -> tuple[list[dict[str, Any]], int]:
            if not table_exists(active_conn, ctx.schema_name, "lookup_orders") or not table_exists(
                active_conn, ctx.schema_name, "lookup_records"
            ):
                return [], 0
            total_count = int(
                active_conn.execute(
                    text(
                        "SELECT COUNT(*) FROM lookup_orders lo "
                        "WHERE lower(lo.requester_email) = lower(:email) "
                        "  AND lo.payment_status = 'paid'"
                    ),
                    {"email": requester_email},
                ).scalar_one()
            )
            rows = (
                active_conn.execute(
                    text(
                        "SELECT lo.id, lo.record_code, lr.category, lr.subject_name, "
                        "lr.status_badge, lr.summary, lr.details_json, lo.fee_cents, "
                        "lo.unlocked_at, lo.created_at "
                        "FROM lookup_orders lo "
                        "JOIN lookup_records lr ON lr.record_code = lo.record_code "
                        "WHERE lower(lo.requester_email) = lower(:email) "
                        "  AND lo.payment_status = 'paid' "
                        "ORDER BY lo.created_at DESC, lo.id ASC LIMIT :limit_val OFFSET :offset_val"
                    ),
                    {"email": requester_email, "limit_val": page_size, "offset_val": offset},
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
                            row["unlocked_at"].isoformat()
                            if row["unlocked_at"] is not None
                            else None
                        ),
                        "created_at": row["created_at"].isoformat(),
                    }
                )
            return results, total_count

        if conn is not None:
            return _query(conn)
        with company_session(ctx) as session_conn:
            return _query(session_conn)

    def count_records(
        self,
        ctx: CompanyContext,
        *,
        conn: Connection | None = None,
    ) -> int:
        def _query(active_conn: Connection) -> int:
            if not table_exists(active_conn, ctx.schema_name, "lookup_records"):
                return 0
            return int(
                active_conn.execute(text("SELECT COUNT(*) FROM lookup_records")).scalar_one()
            )

        if conn is not None:
            return _query(conn)
        with company_session(ctx) as session_conn:
            return _query(session_conn)
