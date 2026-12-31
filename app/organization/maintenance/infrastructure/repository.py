from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Connection, func, insert, or_, select, update

from app.organization.audit.public import list_recent_audit_logs, list_recent_outbox_events
from app.organization.identity.public import (
    get_company_membership,
    list_temp_maintenance_memberships,
    revoke_temp_maintenance_membership,
    update_temp_maintenance_expiry,
    upsert_temp_maintenance_membership,
)
from app.organization.maintenance.infrastructure.models import MaintenanceAccessRequestModel
from app.shared_kernel.domain.constants import (
    DEFAULT_TECH_TTL_DAYS,
    MAX_TECH_TTL_DAYS,
    TRACEABLE_MODULES,
)
from app.shared_kernel.domain.exceptions import ConflictError, NotFoundError, ValidationError
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext
from app.shared_kernel.infrastructure.db.orm import orm_session
from app.shared_kernel.infrastructure.db.pg_introspection import (
    count_table_rows_readonly,
    is_transaction_read_only,
    sample_table_rows_readonly,
    table_exists,
)
from app.shared_kernel.infrastructure.db.session import (
    company_read_only_session,
    company_session,
)
from app.shared_kernel.infrastructure.security.jwt_service import hash_password

_MODULE_TRACE_TABLES: dict[str, tuple[str, ...]] = {
    "commerce": ("categories", "products", "orders", "order_items", "order_refunds"),
    "inventory": ("branch_inventory", "stock_transfers"),
    "accounting": (
        "chart_of_accounts",
        "journal_entries",
        "journal_lines",
        "accounting_period_locks",
    ),
    "hrm": ("employees", "payroll_runs"),
    "lookup": ("lookup_records", "lookup_orders"),
    "blog": ("blog_posts",),
    "async_jobs": ("async_jobs",),
    "audit": (
        "audit_logs",
        "outbox_events",
        "branches",
        "workspace_ui_configs",
        "payment_ledger",
    ),
}

_TABLE_ORDER_COLUMN: dict[str, str] = {
    "categories": "created_at",
    "products": "created_at",
    "orders": "created_at",
    "order_items": "id",
    "order_refunds": "created_at",
    "branch_inventory": "updated_at",
    "stock_transfers": "created_at",
    "chart_of_accounts": "created_at",
    "journal_entries": "created_at",
    "journal_lines": "id",
    "accounting_period_locks": "locked_at",
    "employees": "hired_at",
    "payroll_runs": "created_at",
    "lookup_records": "created_at",
    "lookup_orders": "created_at",
    "blog_posts": "published_at",
    "async_jobs": "created_at",
    "audit_logs": "created_at",
    "outbox_events": "created_at",
    "branches": "created_at",
    "workspace_ui_configs": "updated_at",
    "payment_ledger": "created_at",
}

_MODULE_AUDIT_PREFIXES: dict[str, tuple[str, ...]] = {
    "commerce": ("order.%", "product.%", "catalog.%", "category.%", "commerce.%"),
    "inventory": ("inventory.%", "stock.%"),
    "accounting": ("accounting.%", "journal.%", "period_lock.%"),
    "hrm": ("hrm.%", "employee.%", "payroll.%"),
    "lookup": ("lookup.%",),
    "blog": ("blog.%",),
    "async_jobs": ("jobs.%", "async_jobs.%"),
    "audit": (),
}

_MODULE_OUTBOX_AGGREGATES: dict[str, tuple[str, ...]] = {
    "commerce": ("order", "product", "category", "commerce"),
    "inventory": ("inventory", "stock_transfer"),
    "accounting": ("accounting", "journal_entry"),
    "hrm": ("employee", "payroll_run", "hrm"),
    "lookup": ("lookup", "lookup_record", "lookup_order"),
    "blog": ("blog", "blog_post"),
    "async_jobs": ("async_job", "job"),
    "audit": (),
}

_SENSITIVE_FIELD_FRAGMENTS: tuple[str, ...] = (
    "password",
    "secret",
    "token",
    "hash",
    "signature",
)


def _validate_module_code(module_code: str) -> str:
    norm = module_code.strip().lower()
    if norm not in TRACEABLE_MODULES:
        raise ValidationError(
            f"Unsupported traceable module '{module_code}'. "
            f"Must be one of: {', '.join(TRACEABLE_MODULES)}"
        )
    return norm


def _sanitize_value(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, dict):
        return {
            str(k): _sanitize_value(v)
            for k, v in value.items()
            if not any(frag in str(k).lower() for frag in _SENSITIVE_FIELD_FRAGMENTS)
        }
    if isinstance(value, (list, tuple)):
        return [_sanitize_value(item) for item in value]
    return str(value)


def _sanitize_row(row: Any) -> dict[str, Any]:
    cleaned: dict[str, Any] = {}
    for key, val in dict(row).items():
        key_str = str(key)
        if any(frag in key_str.lower() for frag in _SENSITIVE_FIELD_FRAGMENTS):
            continue
        cleaned[key_str] = _sanitize_value(val)
    return cleaned


def _serialize_request(
    model: MaintenanceAccessRequestModel,
    *,
    db_now: datetime | None = None,
) -> dict[str, Any]:
    stored_status = str(model.status)
    effective_status = stored_status
    if (
        db_now is not None
        and stored_status == "approved"
        and model.revoked_at is None
        and model.expires_at is not None
        and model.expires_at <= db_now
    ):
        effective_status = "expired"
    return {
        "id": str(model.id),
        "technician_user_id": str(model.technician_user_id),
        "technician_email": str(model.technician_email),
        "technician_name": str(model.technician_name or ""),
        "module_code": str(model.module_code),
        "reason": str(model.reason or ""),
        "status": stored_status,
        "effective_status": effective_status,
        "requested_duration_hours": int(model.requested_duration_hours),
        "approved_by_email": str(model.approved_by_email) if model.approved_by_email else None,
        "approved_at": model.approved_at.isoformat() if model.approved_at else None,
        "expires_at": model.expires_at.isoformat() if model.expires_at else None,
        "revoked_at": model.revoked_at.isoformat() if model.revoked_at else None,
        "review_note": str(model.review_note or ""),
        "version_lock": int(model.version_lock),
        "created_at": model.created_at.isoformat() if model.created_at else None,
    }


class SqlAlchemyMaintenanceRepository:
    @staticmethod
    def _clamp_active_grants(
        ctx: CompanyContext, target_user_id: UUID, new_expires_at: datetime
    ) -> None:
        with company_session(ctx) as conn:
            orm_session(conn).execute(
                update(MaintenanceAccessRequestModel)
                .where(
                    MaintenanceAccessRequestModel.technician_user_id == target_user_id,
                    MaintenanceAccessRequestModel.status == "approved",
                    MaintenanceAccessRequestModel.revoked_at.is_(None),
                    MaintenanceAccessRequestModel.expires_at > new_expires_at,
                )
                .values(
                    expires_at=func.least(MaintenanceAccessRequestModel.expires_at, new_expires_at),
                    version_lock=MaintenanceAccessRequestModel.version_lock + 1,
                )
            )

    def list_technicians(self, ctx: CompanyContext) -> list[dict[str, Any]]:
        return list_temp_maintenance_memberships(ctx.company_id)

    def create_technician(
        self,
        ctx: CompanyContext,
        *,
        email: str,
        full_name: str,
        password: str,
        ttl_days: int = DEFAULT_TECH_TTL_DAYS,
        notes: str = "",
    ) -> dict[str, Any]:
        normalized_email = email.strip().lower()
        clean_name = full_name.strip()
        clean_notes = notes.strip()
        if "@" not in normalized_email:
            raise ValidationError("A valid email address is required")
        if not clean_name:
            raise ValidationError("Full name is required")
        if ttl_days < 1 or ttl_days > MAX_TECH_TTL_DAYS:
            raise ValidationError(f"ttl_days must be between 1 and {MAX_TECH_TTL_DAYS}")

        new_expires_at = datetime.now(UTC) + timedelta(days=int(ttl_days))
        tech = upsert_temp_maintenance_membership(
            ctx.company_id,
            email=normalized_email,
            full_name=clean_name,
            password_hash=hash_password(password),
            expires_at=new_expires_at,
            notes=clean_notes,
        )
        self._clamp_active_grants(ctx, UUID(str(tech["user_id"])), new_expires_at)
        return tech

    def update_technician_expiry(
        self, ctx: CompanyContext, target_user_id: UUID, ttl_days: int
    ) -> dict[str, Any]:
        if ttl_days < 1 or ttl_days > MAX_TECH_TTL_DAYS:
            raise ValidationError(f"ttl_days must be between 1 and {MAX_TECH_TTL_DAYS}")

        new_expires_at = datetime.now(UTC) + timedelta(days=int(ttl_days))
        tech = update_temp_maintenance_expiry(
            ctx.company_id,
            target_user_id,
            expires_at=new_expires_at,
        )
        if tech is None:
            raise NotFoundError(
                f"Maintenance technician '{target_user_id}' not found in company '{ctx.slug}'"
            )
        self._clamp_active_grants(ctx, target_user_id, new_expires_at)
        return tech

    def revoke_technician(self, ctx: CompanyContext, target_user_id: UUID) -> dict[str, Any]:
        tech = revoke_temp_maintenance_membership(ctx.company_id, target_user_id)
        if tech is None:
            raise NotFoundError(
                f"Maintenance technician '{target_user_id}' not found in company '{ctx.slug}'"
            )

        with company_session(ctx) as conn:
            orm_session(conn).execute(
                update(MaintenanceAccessRequestModel)
                .where(
                    MaintenanceAccessRequestModel.technician_user_id == target_user_id,
                    MaintenanceAccessRequestModel.status.in_(["pending", "approved"]),
                )
                .values(
                    status="revoked",
                    revoked_at=func.now(),
                    version_lock=MaintenanceAccessRequestModel.version_lock + 1,
                )
            )
        return tech

    def count_pending_requests(
        self,
        ctx: CompanyContext,
        *,
        conn: Connection | None = None,
    ) -> int:
        def _query(active_conn: Connection) -> int:
            return int(
                orm_session(active_conn).scalar(
                    select(func.count())
                    .select_from(MaintenanceAccessRequestModel)
                    .where(MaintenanceAccessRequestModel.status == "pending")
                )
                or 0
            )

        if conn is not None:
            return _query(conn)
        with company_read_only_session(ctx) as session_conn:
            return _query(session_conn)

    def list_requests(
        self,
        ctx: CompanyContext,
        *,
        technician_user_id: UUID | None = None,
        status: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        stmt = select(MaintenanceAccessRequestModel)
        count_stmt = select(func.count()).select_from(MaintenanceAccessRequestModel)

        if technician_user_id is not None:
            stmt = stmt.where(
                MaintenanceAccessRequestModel.technician_user_id == technician_user_id
            )
            count_stmt = count_stmt.where(
                MaintenanceAccessRequestModel.technician_user_id == technician_user_id
            )

        clean_status = status.strip().lower() if status else ""
        if clean_status:
            if clean_status == "expired":
                cond = (
                    (MaintenanceAccessRequestModel.status == "approved")
                    & MaintenanceAccessRequestModel.revoked_at.is_(None)
                    & MaintenanceAccessRequestModel.expires_at.is_not(None)
                    & (MaintenanceAccessRequestModel.expires_at <= func.now())
                )
                stmt = stmt.where(cond)
                count_stmt = count_stmt.where(cond)
            elif clean_status == "approved":
                cond = (
                    (MaintenanceAccessRequestModel.status == "approved")
                    & MaintenanceAccessRequestModel.revoked_at.is_(None)
                    & or_(
                        MaintenanceAccessRequestModel.expires_at.is_(None),
                        MaintenanceAccessRequestModel.expires_at > func.now(),
                    )
                )
                stmt = stmt.where(cond)
                count_stmt = count_stmt.where(cond)
            else:
                stmt = stmt.where(MaintenanceAccessRequestModel.status == clean_status)
                count_stmt = count_stmt.where(MaintenanceAccessRequestModel.status == clean_status)

        offset = (page - 1) * page_size
        with company_read_only_session(ctx) as conn:
            db = orm_session(conn)
            db_now: datetime = conn.execute(select(func.now())).scalar_one()
            total = int(db.scalar(count_stmt) or 0)
            models = db.scalars(
                stmt.order_by(
                    MaintenanceAccessRequestModel.created_at.desc(),
                    MaintenanceAccessRequestModel.id.asc(),
                )
                .limit(page_size)
                .offset(offset)
            ).all()
        return [_serialize_request(m, db_now=db_now) for m in models], total

    def create_access_request(
        self,
        ctx: CompanyContext,
        *,
        principal: AuthPrincipal,
        module_code: str,
        reason: str,
        requested_duration_hours: int = 24,
    ) -> dict[str, Any]:
        norm_module = _validate_module_code(module_code)
        if requested_duration_hours <= 0 or requested_duration_hours > MAX_TECH_TTL_DAYS * 24:
            raise ValidationError(
                f"requested_duration_hours must be between 1 and {MAX_TECH_TTL_DAYS * 24}"
            )

        req_id = uuid4()
        with company_session(ctx) as conn:
            model = (
                orm_session(conn)
                .scalars(
                    insert(MaintenanceAccessRequestModel)
                    .values(
                        id=req_id,
                        company_id=ctx.company_id,
                        technician_user_id=principal.user_id,
                        technician_email=principal.email,
                        technician_name=principal.full_name,
                        module_code=norm_module,
                        reason=reason.strip(),
                        status="pending",
                        requested_duration_hours=int(requested_duration_hours),
                    )
                    .returning(MaintenanceAccessRequestModel)
                )
                .one()
            )
        return _serialize_request(model)

    def review_access_request(
        self,
        ctx: CompanyContext,
        request_id: UUID,
        *,
        approve: bool,
        reviewer_email: str,
        duration_hours: int | None = None,
        review_note: str = "",
    ) -> dict[str, Any]:
        with company_session(ctx) as conn:
            existing = orm_session(conn).scalar(
                select(MaintenanceAccessRequestModel).where(
                    MaintenanceAccessRequestModel.id == request_id
                )
            )
        if existing is None:
            raise NotFoundError(f"Maintenance access request '{request_id}' not found")
        if str(existing.status) != "pending":
            raise ConflictError(f"Maintenance access request is already '{existing.status}'")

        clean_note = review_note.strip()
        if not approve:
            with company_session(ctx) as conn:
                updated = orm_session(conn).scalar(
                    update(MaintenanceAccessRequestModel)
                    .where(
                        MaintenanceAccessRequestModel.id == request_id,
                        MaintenanceAccessRequestModel.status == "pending",
                    )
                    .values(
                        status="rejected",
                        approved_by_email=reviewer_email,
                        approved_at=func.now(),
                        review_note=clean_note,
                        version_lock=MaintenanceAccessRequestModel.version_lock + 1,
                    )
                    .returning(MaintenanceAccessRequestModel)
                )
            if updated is None:
                raise ConflictError("Maintenance access request is no longer pending")
            return _serialize_request(updated)

        tech_uid = existing.technician_user_id
        effective_hours = (
            int(duration_hours)
            if duration_hours is not None
            else int(existing.requested_duration_hours)
        )
        if effective_hours <= 0 or effective_hours > MAX_TECH_TTL_DAYS * 24:
            raise ValidationError(f"duration_hours must be between 1 and {MAX_TECH_TTL_DAYS * 24}")

        membership = get_company_membership(ctx.company_id, tech_uid)
        if membership is None or bool(membership["is_inactive"]):
            raise ConflictError(
                "Technician account is expired or revoked and cannot be granted access"
            )

        now_utc = datetime.now(UTC)
        desired_expiry = now_utc + timedelta(hours=effective_hours)
        raw_exp = membership.get("expires_at")
        if isinstance(raw_exp, str):
            tech_expires_at = datetime.fromisoformat(raw_exp)
            if tech_expires_at.tzinfo is None:
                tech_expires_at = tech_expires_at.replace(tzinfo=UTC)
            grant_expires_at = min(desired_expiry, tech_expires_at)
        else:
            grant_expires_at = desired_expiry

        if grant_expires_at <= now_utc:
            raise ConflictError("Technician account has already expired")

        with company_session(ctx) as conn:
            updated = orm_session(conn).scalar(
                update(MaintenanceAccessRequestModel)
                .where(
                    MaintenanceAccessRequestModel.id == request_id,
                    MaintenanceAccessRequestModel.status == "pending",
                )
                .values(
                    status="approved",
                    approved_by_email=reviewer_email,
                    approved_at=func.now(),
                    expires_at=grant_expires_at,
                    review_note=clean_note,
                    version_lock=MaintenanceAccessRequestModel.version_lock + 1,
                )
                .returning(MaintenanceAccessRequestModel)
            )
        if updated is None:
            raise ConflictError("Maintenance access request is no longer pending")
        return _serialize_request(updated)

    def revoke_access_request(
        self,
        ctx: CompanyContext,
        request_id: UUID,
        *,
        reviewer_email: str,
        review_note: str = "",
    ) -> dict[str, Any]:
        clean_note = review_note.strip()
        with company_session(ctx) as conn:
            db = orm_session(conn)
            existing = db.scalar(
                select(MaintenanceAccessRequestModel).where(
                    MaintenanceAccessRequestModel.id == request_id
                )
            )
            if existing is None:
                raise NotFoundError(f"Maintenance access request '{request_id}' not found")
            if str(existing.status) in {"revoked", "rejected"}:
                raise ConflictError(f"Maintenance access request is already '{existing.status}'")

            update_values: dict[str, Any] = {
                "status": "revoked",
                "revoked_at": func.now(),
                "approved_by_email": func.coalesce(
                    MaintenanceAccessRequestModel.approved_by_email, reviewer_email
                ),
                "version_lock": MaintenanceAccessRequestModel.version_lock + 1,
            }
            if clean_note:
                update_values["review_note"] = clean_note

            row = db.scalars(
                update(MaintenanceAccessRequestModel)
                .where(MaintenanceAccessRequestModel.id == request_id)
                .values(**update_values)
                .returning(MaintenanceAccessRequestModel)
            ).one()
        return _serialize_request(row)

    def has_active_grant(
        self,
        ctx: CompanyContext,
        technician_user_id: UUID,
        module_code: str,
        *,
        conn: Connection | None = None,
    ) -> dict[str, Any] | None:
        norm_module = _validate_module_code(module_code)
        membership = get_company_membership(ctx.company_id, technician_user_id)
        if (
            membership is None
            or bool(membership["is_revoked"])
            or membership.get("expires_at") is None
            or bool(membership["is_expired"])
        ):
            return None

        def _query(active_conn: Connection) -> dict[str, Any] | None:
            model = orm_session(active_conn).scalar(
                select(MaintenanceAccessRequestModel)
                .where(
                    MaintenanceAccessRequestModel.technician_user_id == technician_user_id,
                    MaintenanceAccessRequestModel.module_code == norm_module,
                    MaintenanceAccessRequestModel.status == "approved",
                    MaintenanceAccessRequestModel.revoked_at.is_(None),
                    MaintenanceAccessRequestModel.expires_at.is_not(None),
                    MaintenanceAccessRequestModel.expires_at > func.now(),
                )
                .order_by(MaintenanceAccessRequestModel.expires_at.desc())
                .limit(1)
            )
            return _serialize_request(model) if model is not None else None

        if conn is not None:
            return _query(conn)
        with company_read_only_session(ctx) as session_conn:
            return _query(session_conn)

    def read_module_trace_data(
        self, ctx: CompanyContext, module_code: str, limit: int = 50
    ) -> dict[str, Any]:
        norm_module = _validate_module_code(module_code)
        safe_limit = max(1, min(int(limit), 100))
        candidate_tables = _MODULE_TRACE_TABLES[norm_module]

        tables_payload: list[dict[str, Any]] = []
        with company_read_only_session(ctx) as conn:
            is_read_only = is_transaction_read_only(conn)

            for table_name in candidate_tables:
                if not table_exists(conn, ctx.schema_name, table_name):
                    continue

                row_count = count_table_rows_readonly(conn, ctx.schema_name, table_name)
                order_col = _TABLE_ORDER_COLUMN.get(table_name, "id")
                sample_rows = sample_table_rows_readonly(
                    conn,
                    ctx.schema_name,
                    table_name,
                    limit=safe_limit,
                    order_by=order_col,
                )
                tables_payload.append(
                    {
                        "table_name": table_name,
                        "row_count": row_count,
                        "sample_rows": [_sanitize_row(r) for r in sample_rows],
                    }
                )

        return {
            "company_slug": ctx.slug,
            "module_code": norm_module,
            "read_only_transaction": is_read_only,
            "tables": tables_payload,
        }

    def read_module_trace_logs(
        self,
        ctx: CompanyContext,
        module_code: str,
        limit: int = 50,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        norm_module = _validate_module_code(module_code)
        safe_limit = max(1, min(int(limit), 100))
        audit_prefixes = _MODULE_AUDIT_PREFIXES[norm_module]
        outbox_aggregates = _MODULE_OUTBOX_AGGREGATES[norm_module]

        with company_read_only_session(ctx) as conn:
            is_read_only = is_transaction_read_only(conn)
            audit_rows = list_recent_audit_logs(
                ctx,
                limit=safe_limit,
                action_prefixes=audit_prefixes or None,
                request_id=request_id,
                conn=conn,
            )
            outbox_rows = list_recent_outbox_events(
                ctx,
                limit=safe_limit,
                aggregate_types=outbox_aggregates or None,
                request_id=request_id,
                conn=conn,
            )

        sanitized_audits = [
            _sanitize_row(
                {
                    "id": row["id"],
                    "branch_id": row["branch_id"],
                    "actor_email": row["actor_email"],
                    "actor_role": row["actor_role"],
                    "action": row["action"],
                    "resource_type": row["resource_type"],
                    "resource_id": row["resource_id"],
                    "request_id": row.get("request_id"),
                    "metadata_json": row.get("metadata", {}),
                    "created_at": row["created_at"],
                }
            )
            for row in audit_rows
        ]
        sanitized_outbox = [
            _sanitize_row(
                {
                    "id": row["id"],
                    "aggregate_type": row["aggregate_type"],
                    "aggregate_id": row["aggregate_id"],
                    "event_type": row["event_type"],
                    "payload_json": row.get("payload", {}),
                    "status": row["status"],
                    "attempts": row["attempts"],
                    "max_attempts": row["max_attempts"],
                    "last_error": row["last_error"],
                    "request_id": row.get("request_id"),
                    "available_at": row["available_at"],
                    "processed_at": row["processed_at"],
                    "created_at": row["created_at"],
                }
            )
            for row in outbox_rows
        ]

        return {
            "company_slug": ctx.slug,
            "module_code": norm_module,
            "read_only_transaction": is_read_only,
            "audit_logs": sanitized_audits,
            "outbox_events": sanitized_outbox,
        }
