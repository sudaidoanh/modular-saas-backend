from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Connection, text

from app.shared_kernel.domain.constants import (
    DEFAULT_TECH_TTL_DAYS,
    MAX_TECH_TTL_DAYS,
    TRACEABLE_MODULES,
    Role,
)
from app.shared_kernel.domain.exceptions import ConflictError, NotFoundError, ValidationError
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext
from app.shared_kernel.infrastructure.db.session import (
    company_read_only_session,
    company_session,
    control_session,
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


def _serialize_technician(row: Any) -> dict[str, Any]:
    is_revoked = bool(row["is_revoked"])
    is_expired = bool(row["is_expired"])
    if is_revoked:
        status = "revoked"
    elif is_expired:
        status = "expired"
    else:
        status = "active"
    return {
        "user_id": str(row["user_id"]),
        "email": str(row["email"]),
        "full_name": str(row["full_name"]),
        "role": str(row["role"]),
        "is_temp_maintenance": bool(row["is_temp_maintenance"]),
        "status": status,
        "is_expired": is_expired,
        "is_revoked": is_revoked,
        "expires_at": row["expires_at"].isoformat() if row["expires_at"] else None,
        "revoked_at": row["revoked_at"].isoformat() if row["revoked_at"] else None,
        "notes": str(row["notes"] or ""),
        "created_at": row["created_at"].isoformat() if row["created_at"] else None,
    }


def _serialize_request(row: Any) -> dict[str, Any]:
    stored_status = str(row["status"])
    effective_status = (
        str(row["effective_status"])
        if "effective_status" in row and row["effective_status"] is not None
        else stored_status
    )
    return {
        "id": str(row["id"]),
        "technician_user_id": str(row["technician_user_id"]),
        "technician_email": str(row["technician_email"]),
        "technician_name": str(row["technician_name"] or ""),
        "module_code": str(row["module_code"]),
        "reason": str(row["reason"] or ""),
        "status": stored_status,
        "effective_status": effective_status,
        "requested_duration_hours": int(row["requested_duration_hours"]),
        "approved_by_email": str(row["approved_by_email"]) if row["approved_by_email"] else None,
        "approved_at": row["approved_at"].isoformat() if row["approved_at"] else None,
        "expires_at": row["expires_at"].isoformat() if row["expires_at"] else None,
        "revoked_at": row["revoked_at"].isoformat() if row["revoked_at"] else None,
        "review_note": str(row["review_note"] or ""),
        "version_lock": int(row["version_lock"]),
        "created_at": row["created_at"].isoformat() if row["created_at"] else None,
    }


class SqlAlchemyMaintenanceRepository:
    @staticmethod
    def _clamp_active_grants(
        ctx: CompanyContext, target_user_id: UUID, new_expires_at: datetime
    ) -> None:
        with company_session(ctx) as conn:
            conn.execute(
                text(
                    "UPDATE maintenance_access_requests "
                    "SET expires_at = LEAST(expires_at, :new_exp_set), "
                    "version_lock = version_lock + 1 "
                    "WHERE technician_user_id = :uid "
                    "AND status = 'approved' "
                    "AND revoked_at IS NULL "
                    "AND expires_at > :new_exp_cmp"
                ),
                {
                    "uid": target_user_id,
                    "new_exp_set": new_expires_at,
                    "new_exp_cmp": new_expires_at,
                },
            )

    @staticmethod
    def _load_technician_row(
        conn: Connection, company_id: UUID, user_id: UUID
    ) -> dict[str, Any] | None:
        row = (
            conn.execute(
                text(
                    "SELECT m.user_id, u.email, u.full_name, m.role, "
                    "m.is_temp_maintenance, m.expires_at, m.revoked_at, m.notes, m.created_at, "
                    "(m.revoked_at IS NOT NULL) AS is_revoked, "
                    "(m.expires_at IS NOT NULL AND m.expires_at <= NOW()) AS is_expired "
                    "FROM public.company_memberships m "
                    "JOIN public.users u ON u.id = m.user_id "
                    "WHERE m.company_id = :cid AND m.user_id = :uid "
                    "AND (m.role = 'maintenance_tech' OR m.is_temp_maintenance = TRUE)"
                ),
                {"cid": company_id, "uid": user_id},
            )
            .mappings()
            .first()
        )
        return _serialize_technician(row) if row else None

    def list_technicians(self, ctx: CompanyContext) -> list[dict[str, Any]]:
        with control_session() as conn:
            rows = (
                conn.execute(
                    text(
                        "SELECT m.user_id, u.email, u.full_name, m.role, "
                        "m.is_temp_maintenance, m.expires_at, m.revoked_at, "
                        "m.notes, m.created_at, "
                        "(m.revoked_at IS NOT NULL) AS is_revoked, "
                        "(m.expires_at IS NOT NULL AND m.expires_at <= NOW()) AS is_expired "
                        "FROM public.company_memberships m "
                        "JOIN public.users u ON u.id = m.user_id "
                        "WHERE m.company_id = :cid "
                        "AND (m.role = 'maintenance_tech' OR m.is_temp_maintenance = TRUE) "
                        "ORDER BY m.created_at DESC, u.email ASC"
                    ),
                    {"cid": ctx.company_id},
                )
                .mappings()
                .all()
            )
        return [_serialize_technician(r) for r in rows]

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

        with control_session() as conn:
            existing = (
                conn.execute(
                    text(
                        "SELECT id, email, full_name, is_platform_admin "
                        "FROM public.users WHERE lower(email) = lower(:email)"
                    ),
                    {"email": normalized_email},
                )
                .mappings()
                .first()
            )

            if existing:
                if bool(existing["is_platform_admin"]):
                    raise ConflictError(
                        "Platform administrator accounts cannot be added as maintenance technicians"
                    )
                user_id = UUID(str(existing["id"]))
                memberships = (
                    conn.execute(
                        text(
                            "SELECT company_id, role, is_temp_maintenance "
                            "FROM public.company_memberships WHERE user_id = :uid"
                        ),
                        {"uid": user_id},
                    )
                    .mappings()
                    .all()
                )
                for m in memberships:
                    m_cid = UUID(str(m["company_id"]))
                    if m_cid == ctx.company_id:
                        if str(m["role"]) != Role.MAINTENANCE_TECH.value and not bool(
                            m["is_temp_maintenance"]
                        ):
                            raise ConflictError(
                                "User already has a non-maintenance role in this company"
                            )
                    else:
                        raise ConflictError("Email is already registered to another tenant account")

                conn.execute(
                    text(
                        "UPDATE public.users SET full_name = :full_name, "
                        "password_hash = :password_hash WHERE id = :uid"
                    ),
                    {
                        "full_name": clean_name,
                        "password_hash": hash_password(password),
                        "uid": user_id,
                    },
                )
            else:
                user_id = uuid4()
                conn.execute(
                    text(
                        "INSERT INTO public.users "
                        "(id, email, full_name, password_hash, is_platform_admin) "
                        "VALUES (:id, :email, :full_name, :password_hash, FALSE)"
                    ),
                    {
                        "id": user_id,
                        "email": normalized_email,
                        "full_name": clean_name,
                        "password_hash": hash_password(password),
                    },
                )

            upsert_row = (
                conn.execute(
                    text(
                        "INSERT INTO public.company_memberships "
                        "(id, user_id, company_id, role, branch_id, is_temp_maintenance, "
                        "expires_at, revoked_at, notes) "
                        "VALUES (:mid, :uid, :cid, 'maintenance_tech', NULL, TRUE, "
                        "NOW() + make_interval(days => :ttl_days), NULL, :notes) "
                        "ON CONFLICT (user_id, company_id) DO UPDATE SET "
                        "role = 'maintenance_tech', "
                        "branch_id = NULL, "
                        "is_temp_maintenance = TRUE, "
                        "expires_at = EXCLUDED.expires_at, "
                        "revoked_at = NULL, "
                        "notes = EXCLUDED.notes "
                        "RETURNING expires_at"
                    ),
                    {
                        "mid": uuid4(),
                        "uid": user_id,
                        "cid": ctx.company_id,
                        "ttl_days": int(ttl_days),
                        "notes": clean_notes,
                    },
                )
                .mappings()
                .one()
            )
            new_expires_at: datetime = upsert_row["expires_at"]
            tech = self._load_technician_row(conn, ctx.company_id, user_id)

        if tech is None:
            raise NotFoundError(f"Failed to load created maintenance technician '{user_id}'")
        self._clamp_active_grants(ctx, user_id, new_expires_at)
        return tech

    def update_technician_expiry(
        self, ctx: CompanyContext, target_user_id: UUID, ttl_days: int
    ) -> dict[str, Any]:
        if ttl_days < 1 or ttl_days > MAX_TECH_TTL_DAYS:
            raise ValidationError(f"ttl_days must be between 1 and {MAX_TECH_TTL_DAYS}")

        with control_session() as conn:
            updated = (
                conn.execute(
                    text(
                        "UPDATE public.company_memberships "
                        "SET expires_at = NOW() + make_interval(days => :ttl_days), "
                        "revoked_at = NULL "
                        "WHERE company_id = :cid AND user_id = :uid "
                        "AND (role = 'maintenance_tech' OR is_temp_maintenance = TRUE) "
                        "RETURNING user_id, expires_at"
                    ),
                    {"cid": ctx.company_id, "uid": target_user_id, "ttl_days": int(ttl_days)},
                )
                .mappings()
                .first()
            )
            if not updated:
                raise NotFoundError(
                    f"Maintenance technician '{target_user_id}' not found in company '{ctx.slug}'"
                )
            new_expires_at: datetime = updated["expires_at"]
            tech = self._load_technician_row(conn, ctx.company_id, target_user_id)

        if tech is None:
            raise NotFoundError(
                f"Maintenance technician '{target_user_id}' not found in company '{ctx.slug}'"
            )
        self._clamp_active_grants(ctx, target_user_id, new_expires_at)
        return tech

    def revoke_technician(self, ctx: CompanyContext, target_user_id: UUID) -> dict[str, Any]:
        with control_session() as conn:
            updated = conn.execute(
                text(
                    "UPDATE public.company_memberships "
                    "SET revoked_at = NOW() "
                    "WHERE company_id = :cid AND user_id = :uid "
                    "AND (role = 'maintenance_tech' OR is_temp_maintenance = TRUE) "
                    "RETURNING user_id"
                ),
                {"cid": ctx.company_id, "uid": target_user_id},
            ).first()
            if not updated:
                raise NotFoundError(
                    f"Maintenance technician '{target_user_id}' not found in company '{ctx.slug}'"
                )
            tech = self._load_technician_row(conn, ctx.company_id, target_user_id)

        with company_session(ctx) as conn:
            conn.execute(
                text(
                    "UPDATE maintenance_access_requests "
                    "SET status = 'revoked', revoked_at = NOW(), version_lock = version_lock + 1 "
                    "WHERE technician_user_id = :uid AND status IN ('pending', 'approved')"
                ),
                {"uid": target_user_id},
            )

        if tech is None:
            raise NotFoundError(
                f"Maintenance technician '{target_user_id}' not found in company '{ctx.slug}'"
            )
        return tech

    def list_requests(
        self,
        ctx: CompanyContext,
        *,
        technician_user_id: UUID | None = None,
        status: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        where_clauses = ["1=1"]
        params: dict[str, Any] = {}
        if technician_user_id is not None:
            where_clauses.append("technician_user_id = :tech_uid")
            params["tech_uid"] = technician_user_id

        clean_status = status.strip().lower() if status else ""
        if clean_status:
            if clean_status == "expired":
                where_clauses.append(
                    "status = 'approved' AND revoked_at IS NULL "
                    "AND expires_at IS NOT NULL AND expires_at <= NOW()"
                )
            elif clean_status == "approved":
                where_clauses.append(
                    "status = 'approved' AND revoked_at IS NULL "
                    "AND (expires_at IS NULL OR expires_at > NOW())"
                )
            else:
                where_clauses.append("status = :status_val")
                params["status_val"] = clean_status

        where_sql = "WHERE " + " AND ".join(where_clauses)
        offset = (page - 1) * page_size

        with company_session(ctx) as conn:
            total = int(
                conn.execute(
                    text(f"SELECT COUNT(*) FROM maintenance_access_requests {where_sql}"),
                    params,
                ).scalar_one()
            )
            rows = (
                conn.execute(
                    text(
                        "SELECT id, technician_user_id, technician_email, technician_name, "
                        "module_code, reason, status, "
                        "CASE WHEN status = 'approved' AND revoked_at IS NULL "
                        "AND expires_at IS NOT NULL AND expires_at <= NOW() "
                        "THEN 'expired' ELSE status END AS effective_status, "
                        "requested_duration_hours, approved_by_email, approved_at, "
                        "expires_at, revoked_at, review_note, version_lock, created_at "
                        f"FROM maintenance_access_requests {where_sql} "
                        "ORDER BY created_at DESC, id ASC "
                        "LIMIT :limit_val OFFSET :offset_val"
                    ),
                    {**params, "limit_val": page_size, "offset_val": offset},
                )
                .mappings()
                .all()
            )
        return [_serialize_request(r) for r in rows], total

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
            row = (
                conn.execute(
                    text(
                        "INSERT INTO maintenance_access_requests "
                        "(id, company_id, technician_user_id, technician_email, technician_name, "
                        "module_code, reason, status, requested_duration_hours) "
                        "VALUES (:id, :cid, :tech_uid, :tech_email, :tech_name, "
                        ":module_code, :reason, 'pending', :req_hours) "
                        "RETURNING id, technician_user_id, technician_email, technician_name, "
                        "module_code, reason, status, status AS effective_status, "
                        "requested_duration_hours, approved_by_email, approved_at, "
                        "expires_at, revoked_at, review_note, version_lock, created_at"
                    ),
                    {
                        "id": req_id,
                        "cid": ctx.company_id,
                        "tech_uid": principal.user_id,
                        "tech_email": principal.email,
                        "tech_name": principal.full_name,
                        "module_code": norm_module,
                        "reason": reason.strip(),
                        "req_hours": int(requested_duration_hours),
                    },
                )
                .mappings()
                .one()
            )
        return _serialize_request(row)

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
            req_row = (
                conn.execute(
                    text(
                        "SELECT id, technician_user_id, status, requested_duration_hours "
                        "FROM maintenance_access_requests WHERE id = :rid"
                    ),
                    {"rid": request_id},
                )
                .mappings()
                .first()
            )
        if not req_row:
            raise NotFoundError(f"Maintenance access request '{request_id}' not found")
        if str(req_row["status"]) != "pending":
            raise ConflictError(f"Maintenance access request is already '{req_row['status']}'")

        clean_note = review_note.strip()
        if not approve:
            with company_session(ctx) as conn:
                updated = (
                    conn.execute(
                        text(
                            "UPDATE maintenance_access_requests "
                            "SET status = 'rejected', approved_by_email = :rev_email, "
                            "approved_at = NOW(), review_note = :note_val, "
                            "version_lock = version_lock + 1 "
                            "WHERE id = :rid AND status = 'pending' "
                            "RETURNING id, technician_user_id, technician_email, technician_name, "
                            "module_code, reason, status, status AS effective_status, "
                            "requested_duration_hours, approved_by_email, approved_at, "
                            "expires_at, revoked_at, review_note, version_lock, created_at"
                        ),
                        {
                            "rid": request_id,
                            "rev_email": reviewer_email,
                            "note_val": clean_note,
                        },
                    )
                    .mappings()
                    .first()
                )
            if not updated:
                raise ConflictError("Maintenance access request is no longer pending")
            return _serialize_request(updated)

        tech_uid = UUID(str(req_row["technician_user_id"]))
        effective_hours = (
            int(duration_hours)
            if duration_hours is not None
            else int(req_row["requested_duration_hours"])
        )
        if effective_hours <= 0 or effective_hours > MAX_TECH_TTL_DAYS * 24:
            raise ValidationError(f"duration_hours must be between 1 and {MAX_TECH_TTL_DAYS * 24}")

        with control_session() as conn:
            membership = (
                conn.execute(
                    text(
                        "SELECT expires_at, revoked_at, "
                        "(revoked_at IS NOT NULL OR "
                        "(expires_at IS NOT NULL AND expires_at <= NOW())) AS is_inactive "
                        "FROM public.company_memberships "
                        "WHERE company_id = :cid AND user_id = :uid"
                    ),
                    {"cid": ctx.company_id, "uid": tech_uid},
                )
                .mappings()
                .first()
            )
        if not membership or bool(membership["is_inactive"]):
            raise ConflictError(
                "Technician account is expired or revoked and cannot be granted access"
            )

        now_utc = datetime.now(UTC)
        desired_expiry = now_utc + timedelta(hours=effective_hours)
        tech_expires_at: datetime | None = membership["expires_at"]
        if tech_expires_at is not None:
            if tech_expires_at.tzinfo is None:
                tech_expires_at = tech_expires_at.replace(tzinfo=UTC)
            grant_expires_at = min(desired_expiry, tech_expires_at)
        else:
            grant_expires_at = desired_expiry

        if grant_expires_at <= now_utc:
            raise ConflictError("Technician account has already expired")

        with company_session(ctx) as conn:
            updated = (
                conn.execute(
                    text(
                        "UPDATE maintenance_access_requests "
                        "SET status = 'approved', approved_by_email = :rev_email, "
                        "approved_at = NOW(), expires_at = :grant_exp, "
                        "review_note = :note_val, version_lock = version_lock + 1 "
                        "WHERE id = :rid AND status = 'pending' "
                        "RETURNING id, technician_user_id, technician_email, technician_name, "
                        "module_code, reason, status, status AS effective_status, "
                        "requested_duration_hours, approved_by_email, approved_at, "
                        "expires_at, revoked_at, review_note, version_lock, created_at"
                    ),
                    {
                        "rid": request_id,
                        "rev_email": reviewer_email,
                        "grant_exp": grant_expires_at,
                        "note_val": clean_note,
                    },
                )
                .mappings()
                .first()
            )
        if not updated:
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
            existing = (
                conn.execute(
                    text("SELECT id, status FROM maintenance_access_requests WHERE id = :rid"),
                    {"rid": request_id},
                )
                .mappings()
                .first()
            )
            if not existing:
                raise NotFoundError(f"Maintenance access request '{request_id}' not found")
            if str(existing["status"]) in {"revoked", "rejected"}:
                raise ConflictError(f"Maintenance access request is already '{existing['status']}'")

            if clean_note:
                row = (
                    conn.execute(
                        text(
                            "UPDATE maintenance_access_requests "
                            "SET status = 'revoked', revoked_at = NOW(), "
                            "approved_by_email = COALESCE(approved_by_email, :rev_email), "
                            "review_note = :note_val, version_lock = version_lock + 1 "
                            "WHERE id = :rid "
                            "RETURNING id, technician_user_id, technician_email, technician_name, "
                            "module_code, reason, status, status AS effective_status, "
                            "requested_duration_hours, approved_by_email, approved_at, "
                            "expires_at, revoked_at, review_note, version_lock, created_at"
                        ),
                        {"rid": request_id, "rev_email": reviewer_email, "note_val": clean_note},
                    )
                    .mappings()
                    .one()
                )
            else:
                row = (
                    conn.execute(
                        text(
                            "UPDATE maintenance_access_requests "
                            "SET status = 'revoked', revoked_at = NOW(), "
                            "approved_by_email = COALESCE(approved_by_email, :rev_email), "
                            "version_lock = version_lock + 1 "
                            "WHERE id = :rid "
                            "RETURNING id, technician_user_id, technician_email, technician_name, "
                            "module_code, reason, status, status AS effective_status, "
                            "requested_duration_hours, approved_by_email, approved_at, "
                            "expires_at, revoked_at, review_note, version_lock, created_at"
                        ),
                        {"rid": request_id, "rev_email": reviewer_email},
                    )
                    .mappings()
                    .one()
                )
        return _serialize_request(row)

    def has_active_grant(
        self, ctx: CompanyContext, technician_user_id: UUID, module_code: str
    ) -> dict[str, Any] | None:
        norm_module = _validate_module_code(module_code)
        with control_session() as conn:
            active_membership = conn.execute(
                text(
                    "SELECT 1 FROM public.company_memberships "
                    "WHERE company_id = :cid AND user_id = :uid "
                    "AND revoked_at IS NULL "
                    "AND expires_at IS NOT NULL "
                    "AND expires_at > NOW()"
                ),
                {"cid": ctx.company_id, "uid": technician_user_id},
            ).first()
        if not active_membership:
            return None

        with company_session(ctx) as conn:
            row = (
                conn.execute(
                    text(
                        "SELECT id, technician_user_id, technician_email, technician_name, "
                        "module_code, reason, status, status AS effective_status, "
                        "requested_duration_hours, approved_by_email, approved_at, "
                        "expires_at, revoked_at, review_note, version_lock, created_at "
                        "FROM maintenance_access_requests "
                        "WHERE technician_user_id = :uid AND module_code = :mcode "
                        "AND status = 'approved' AND revoked_at IS NULL "
                        "AND expires_at IS NOT NULL AND expires_at > NOW() "
                        "ORDER BY expires_at DESC LIMIT 1"
                    ),
                    {"uid": technician_user_id, "mcode": norm_module},
                )
                .mappings()
                .first()
            )
        return _serialize_request(row) if row else None

    def read_module_trace_data(
        self, ctx: CompanyContext, module_code: str, limit: int = 50
    ) -> dict[str, Any]:
        norm_module = _validate_module_code(module_code)
        safe_limit = max(1, min(int(limit), 100))
        candidate_tables = _MODULE_TRACE_TABLES[norm_module]

        tables_payload: list[dict[str, Any]] = []
        with company_read_only_session(ctx) as conn:
            ro_flag = str(conn.execute(text("SHOW transaction_read_only")).scalar_one()).lower()
            is_read_only = ro_flag == "on"

            for table_name in candidate_tables:
                qualified = f"{ctx.schema_name}.{table_name}"
                reg = conn.execute(
                    text("SELECT to_regclass(:tname)"),
                    {"tname": qualified},
                ).scalar_one()
                if reg is None:
                    continue

                row_count = int(
                    conn.execute(text(f"SELECT COUNT(*) FROM {table_name}")).scalar_one()
                )
                order_col = _TABLE_ORDER_COLUMN.get(table_name, "id")
                sample_rows = (
                    conn.execute(
                        text(
                            f"SELECT * FROM {table_name} "
                            f"ORDER BY {order_col} DESC NULLS LAST LIMIT :lim"
                        ),
                        {"lim": safe_limit},
                    )
                    .mappings()
                    .all()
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
        self, ctx: CompanyContext, module_code: str, limit: int = 50
    ) -> dict[str, Any]:
        norm_module = _validate_module_code(module_code)
        safe_limit = max(1, min(int(limit), 100))
        audit_prefixes = _MODULE_AUDIT_PREFIXES[norm_module]
        outbox_aggregates = _MODULE_OUTBOX_AGGREGATES[norm_module]

        with company_read_only_session(ctx) as conn:
            ro_flag = str(conn.execute(text("SHOW transaction_read_only")).scalar_one()).lower()
            is_read_only = ro_flag == "on"

            if audit_prefixes:
                like_clauses = [f"action LIKE :p_{idx}" for idx in range(len(audit_prefixes))]
                audit_params: dict[str, Any] = {
                    f"p_{idx}": pref for idx, pref in enumerate(audit_prefixes)
                }
                audit_params["lim"] = safe_limit
                audit_where = "WHERE " + " OR ".join(like_clauses)
            else:
                audit_where = ""
                audit_params = {"lim": safe_limit}

            audit_rows = (
                conn.execute(
                    text(
                        "SELECT id, branch_id, actor_email, actor_role, action, "
                        "resource_type, resource_id, metadata_json, created_at "
                        f"FROM audit_logs {audit_where} "
                        "ORDER BY created_at DESC, id ASC LIMIT :lim"
                    ),
                    audit_params,
                )
                .mappings()
                .all()
            )

            if outbox_aggregates:
                agg_placeholders = [f":a_{idx}" for idx in range(len(outbox_aggregates))]
                outbox_params: dict[str, Any] = {
                    f"a_{idx}": agg for idx, agg in enumerate(outbox_aggregates)
                }
                outbox_params["lim"] = safe_limit
                outbox_where = f"WHERE aggregate_type IN ({', '.join(agg_placeholders)})"
            else:
                outbox_where = ""
                outbox_params = {"lim": safe_limit}

            outbox_rows = (
                conn.execute(
                    text(
                        "SELECT id, aggregate_type, aggregate_id, event_type, "
                        "payload_json, status, attempts, max_attempts, last_error, "
                        "available_at, processed_at, created_at "
                        f"FROM outbox_events {outbox_where} "
                        "ORDER BY created_at DESC, id ASC LIMIT :lim"
                    ),
                    outbox_params,
                )
                .mappings()
                .all()
            )

        return {
            "company_slug": ctx.slug,
            "module_code": norm_module,
            "read_only_transaction": is_read_only,
            "audit_logs": [_sanitize_row(r) for r in audit_rows],
            "outbox_events": [_sanitize_row(r) for r in outbox_rows],
        }
