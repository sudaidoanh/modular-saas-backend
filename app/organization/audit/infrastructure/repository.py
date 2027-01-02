from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Connection, func, insert, or_, select, update

from app.organization.audit.infrastructure.models import AuditLogModel, OutboxEventModel
from app.organization.branches.public import get_branches_by_ids
from app.shared_kernel.domain.exceptions import ValidationError
from app.shared_kernel.domain.ports import MailPort, TransactionHandle
from app.shared_kernel.domain.value_objects import CompanyContext
from app.shared_kernel.infrastructure.db.orm import orm_session
from app.shared_kernel.infrastructure.db.session import (
    company_read_only_session,
    company_session,
    narrow_connection,
)
from app.shared_kernel.infrastructure.observability.request_context import (
    bind_request_context,
    get_request_id,
)
from app.shared_kernel.infrastructure.realtime.dynamic_outbox_queue import dynamic_outbox_queue

logger = logging.getLogger(__name__)


def _parse_uuid(value: str, field_name: str) -> UUID:
    try:
        return UUID(value)
    except ValueError as exc:
        raise ValidationError(f"Invalid {field_name}: '{value}'") from exc


def _serialize_audit(
    model: AuditLogModel,
    *,
    include_branch_name: bool = False,
    branch_name: str | None = None,
) -> dict[str, Any]:
    item: dict[str, Any] = {
        "id": str(model.id),
        "branch_id": str(model.branch_id) if model.branch_id else None,
        "actor_email": str(model.actor_email),
        "actor_role": str(model.actor_role),
        "action": str(model.action),
        "resource_type": str(model.resource_type),
        "resource_id": str(model.resource_id),
        "metadata": dict(model.metadata_json) if model.metadata_json else {},
        "request_id": model.request_id,
        "created_at": model.created_at.isoformat(),
    }
    if include_branch_name:
        item["branch_name"] = branch_name
    return item


def _serialize_outbox(model: OutboxEventModel) -> dict[str, Any]:
    return {
        "id": str(model.id),
        "aggregate_type": str(model.aggregate_type),
        "aggregate_id": str(model.aggregate_id),
        "event_type": str(model.event_type),
        "payload": dict(model.payload_json) if model.payload_json else {},
        "status": str(model.status),
        "attempts": int(model.attempts),
        "max_attempts": int(model.max_attempts),
        "last_error": str(model.last_error),
        "request_id": model.request_id,
        "available_at": model.available_at.isoformat(),
        "processed_at": model.processed_at.isoformat() if model.processed_at else None,
        "created_at": model.created_at.isoformat(),
    }


class SqlAlchemyAuditRepository:
    @staticmethod
    def _insert_audit_row(
        conn: Connection,
        ctx: CompanyContext,
        *,
        actor_email: str,
        actor_role: str,
        action: str,
        resource_type: str,
        resource_id: str,
        metadata: dict[str, Any] | None,
        branch_id: UUID | None,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        log_id = uuid4()
        effective_req_id = request_id if request_id is not None else get_request_id()
        model = (
            orm_session(conn)
            .scalars(
                insert(AuditLogModel)
                .values(
                    id=log_id,
                    company_id=ctx.company_id,
                    branch_id=branch_id,
                    actor_email=actor_email.strip(),
                    actor_role=actor_role.strip(),
                    action=action.strip(),
                    resource_type=resource_type.strip(),
                    resource_id=resource_id.strip(),
                    metadata_json=dict(metadata) if metadata else {},
                    request_id=effective_req_id,
                )
                .returning(AuditLogModel)
            )
            .one()
        )
        return _serialize_audit(model)

    def record_event(
        self,
        ctx: CompanyContext,
        actor_email: str,
        actor_role: str,
        action: str,
        resource_type: str,
        resource_id: str,
        metadata: dict[str, Any] | None = None,
        branch_id: UUID | None = None,
        request_id: str | None = None,
        conn: TransactionHandle | None = None,
    ) -> dict[str, Any]:
        sa_conn = narrow_connection(conn)
        if sa_conn is not None:
            return self._insert_audit_row(
                sa_conn,
                ctx,
                actor_email=actor_email,
                actor_role=actor_role,
                action=action,
                resource_type=resource_type,
                resource_id=resource_id,
                metadata=metadata,
                branch_id=branch_id,
                request_id=request_id,
            )
        with company_session(ctx) as session_conn:
            return self._insert_audit_row(
                session_conn,
                ctx,
                actor_email=actor_email,
                actor_role=actor_role,
                action=action,
                resource_type=resource_type,
                resource_id=resource_id,
                metadata=metadata,
                branch_id=branch_id,
                request_id=request_id,
            )

    def _enrich_audit_models(
        self,
        ctx: CompanyContext,
        conn: Connection,
        models: list[AuditLogModel],
    ) -> list[dict[str, Any]]:
        branch_ids = [m.branch_id for m in models if m.branch_id is not None]
        branch_map = get_branches_by_ids(ctx, branch_ids, conn=conn) if branch_ids else {}
        return [
            _serialize_audit(
                m,
                include_branch_name=True,
                branch_name=(
                    str(branch_map[m.branch_id]["name"])
                    if m.branch_id is not None and m.branch_id in branch_map
                    else None
                ),
            )
            for m in models
        ]

    def list_logs_paginated(
        self,
        ctx: CompanyContext,
        branch_id: str | None = None,
        q: str | None = None,
        action: str | None = None,
        request_id: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        stmt = select(AuditLogModel)
        count_stmt = select(func.count()).select_from(AuditLogModel)

        if branch_id:
            bid = _parse_uuid(branch_id, "branch_id")
            stmt = stmt.where(AuditLogModel.branch_id == bid)
            count_stmt = count_stmt.where(AuditLogModel.branch_id == bid)

        clean_action = action.strip() if action else ""
        if clean_action:
            stmt = stmt.where(AuditLogModel.action == clean_action)
            count_stmt = count_stmt.where(AuditLogModel.action == clean_action)

        clean_req = request_id.strip() if request_id else ""
        if clean_req:
            req_cond = AuditLogModel.request_id.startswith(clean_req, autoescape=True)
            stmt = stmt.where(req_cond)
            count_stmt = count_stmt.where(req_cond)

        clean_q = q.strip() if q else ""
        if clean_q:
            pattern = f"%{clean_q}%"
            q_cond = or_(
                AuditLogModel.actor_email.ilike(pattern),
                AuditLogModel.action.ilike(pattern),
                AuditLogModel.resource_type.ilike(pattern),
                AuditLogModel.resource_id.ilike(pattern),
                AuditLogModel.request_id.ilike(pattern),
            )
            stmt = stmt.where(q_cond)
            count_stmt = count_stmt.where(q_cond)

        offset = (page - 1) * page_size
        with company_read_only_session(ctx) as conn:
            db = orm_session(conn)
            total = int(db.scalar(count_stmt) or 0)
            models = list(
                db.scalars(
                    stmt.order_by(AuditLogModel.created_at.desc(), AuditLogModel.id.asc())
                    .limit(page_size)
                    .offset(offset)
                ).all()
            )
            items = self._enrich_audit_models(ctx, conn, models)
            return items, total

    def list_recent_logs(
        self,
        ctx: CompanyContext,
        *,
        limit: int = 50,
        branch_id: UUID | str | None = None,
        action: str | None = None,
        action_prefixes: Sequence[str] | None = None,
        request_id: str | None = None,
        conn: TransactionHandle | None = None,
    ) -> list[dict[str, Any]]:
        sa_conn = narrow_connection(conn)
        stmt = select(AuditLogModel)
        if branch_id is not None:
            bid = branch_id if isinstance(branch_id, UUID) else _parse_uuid(branch_id, "branch_id")
            stmt = stmt.where(AuditLogModel.branch_id == bid)
        clean_action = action.strip() if action else ""
        if clean_action:
            stmt = stmt.where(AuditLogModel.action == clean_action)
        if action_prefixes:
            stmt = stmt.where(or_(*[AuditLogModel.action.like(pref) for pref in action_prefixes]))
        clean_req = request_id.strip() if request_id else ""
        if clean_req:
            stmt = stmt.where(AuditLogModel.request_id.startswith(clean_req, autoescape=True))

        safe_limit = max(1, min(int(limit), 500))
        ordered_stmt = stmt.order_by(AuditLogModel.created_at.desc(), AuditLogModel.id.asc()).limit(
            safe_limit
        )

        def _query(active_conn: Connection) -> list[dict[str, Any]]:
            models = list(orm_session(active_conn).scalars(ordered_stmt).all())
            return self._enrich_audit_models(ctx, active_conn, models)

        if sa_conn is not None:
            return _query(sa_conn)
        with company_read_only_session(ctx) as session_conn:
            return _query(session_conn)

    def list_logs_by_request_id(
        self,
        ctx: CompanyContext,
        request_id: str,
        *,
        limit: int = 200,
        conn: TransactionHandle | None = None,
    ) -> list[dict[str, Any]]:
        sa_conn = narrow_connection(conn)
        clean_req = request_id.strip()
        if not clean_req:
            return []
        safe_limit = max(1, min(int(limit), 500))
        ordered_stmt = (
            select(AuditLogModel)
            .where(AuditLogModel.request_id == clean_req)
            .order_by(AuditLogModel.created_at.asc(), AuditLogModel.id.asc())
            .limit(safe_limit)
        )

        def _query(active_conn: Connection) -> list[dict[str, Any]]:
            models = list(orm_session(active_conn).scalars(ordered_stmt).all())
            return self._enrich_audit_models(ctx, active_conn, models)

        if sa_conn is not None:
            return _query(sa_conn)
        with company_read_only_session(ctx) as session_conn:
            return _query(session_conn)

    def count_logs(
        self,
        ctx: CompanyContext,
        *,
        conn: TransactionHandle | None = None,
    ) -> int:
        sa_conn = narrow_connection(conn)

        def _query(active_conn: Connection) -> int:
            return int(
                orm_session(active_conn).scalar(select(func.count()).select_from(AuditLogModel))
                or 0
            )

        if sa_conn is not None:
            return _query(sa_conn)
        with company_read_only_session(ctx) as session_conn:
            return _query(session_conn)


class SqlAlchemyOutboxRepository:
    @staticmethod
    def _insert_outbox_row(
        conn: Connection,
        ctx: CompanyContext,
        *,
        aggregate_type: str,
        aggregate_id: str,
        event_type: str,
        payload: dict[str, Any],
        max_attempts: int,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        if max_attempts <= 0:
            raise ValidationError("max_attempts must be greater than zero")
        event_id = uuid4()
        effective_req_id = request_id if request_id is not None else get_request_id()
        model = (
            orm_session(conn)
            .scalars(
                insert(OutboxEventModel)
                .values(
                    id=event_id,
                    company_id=ctx.company_id,
                    aggregate_type=aggregate_type.strip(),
                    aggregate_id=aggregate_id.strip(),
                    event_type=event_type.strip(),
                    payload_json=dict(payload),
                    status="pending",
                    attempts=0,
                    max_attempts=int(max_attempts),
                    request_id=effective_req_id,
                )
                .returning(OutboxEventModel)
            )
            .one()
        )
        return _serialize_outbox(model)

    def enqueue_event(
        self,
        ctx: CompanyContext,
        aggregate_type: str,
        aggregate_id: str,
        event_type: str,
        payload: dict[str, Any],
        max_attempts: int = 3,
        request_id: str | None = None,
        conn: TransactionHandle | None = None,
    ) -> dict[str, Any]:
        sa_conn = narrow_connection(conn)
        if sa_conn is not None:
            row = self._insert_outbox_row(
                sa_conn,
                ctx,
                aggregate_type=aggregate_type,
                aggregate_id=aggregate_id,
                event_type=event_type,
                payload=payload,
                max_attempts=max_attempts,
                request_id=request_id,
            )
            pending = sa_conn.info.get("pending_outbox_dispatches")
            if isinstance(pending, list):
                pending.append((ctx.slug, str(row["id"])))
            return row
        with company_session(ctx) as session_conn:
            row = self._insert_outbox_row(
                session_conn,
                ctx,
                aggregate_type=aggregate_type,
                aggregate_id=aggregate_id,
                event_type=event_type,
                payload=payload,
                max_attempts=max_attempts,
                request_id=request_id,
            )
        try:
            dynamic_outbox_queue.dispatch_if_enabled(ctx.slug, str(row["id"]))
        except Exception:
            logger.warning(
                "Post-commit outbox dispatch failed for company=%s event=%s",
                ctx.slug,
                row["id"],
                exc_info=True,
            )
        return row

    def list_events_paginated(
        self,
        ctx: CompanyContext,
        status: str | None = None,
        request_id: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        stmt = select(OutboxEventModel)
        count_stmt = select(func.count()).select_from(OutboxEventModel)

        clean_status = status.strip() if status else ""
        if clean_status:
            stmt = stmt.where(OutboxEventModel.status == clean_status)
            count_stmt = count_stmt.where(OutboxEventModel.status == clean_status)

        clean_req = request_id.strip() if request_id else ""
        if clean_req:
            req_cond = OutboxEventModel.request_id.startswith(clean_req, autoescape=True)
            stmt = stmt.where(req_cond)
            count_stmt = count_stmt.where(req_cond)

        offset = (page - 1) * page_size
        with company_read_only_session(ctx) as conn:
            db = orm_session(conn)
            total = int(db.scalar(count_stmt) or 0)
            models = db.scalars(
                stmt.order_by(OutboxEventModel.created_at.desc(), OutboxEventModel.id.asc())
                .limit(page_size)
                .offset(offset)
            ).all()
            return [_serialize_outbox(m) for m in models], total

    def list_recent_events(
        self,
        ctx: CompanyContext,
        *,
        limit: int = 50,
        status: str | None = None,
        aggregate_types: Sequence[str] | None = None,
        request_id: str | None = None,
        conn: TransactionHandle | None = None,
    ) -> list[dict[str, Any]]:
        sa_conn = narrow_connection(conn)
        stmt = select(OutboxEventModel)
        clean_status = status.strip() if status else ""
        if clean_status:
            stmt = stmt.where(OutboxEventModel.status == clean_status)
        if aggregate_types:
            stmt = stmt.where(OutboxEventModel.aggregate_type.in_(list(aggregate_types)))
        clean_req = request_id.strip() if request_id else ""
        if clean_req:
            stmt = stmt.where(OutboxEventModel.request_id.startswith(clean_req, autoescape=True))
        safe_limit = max(1, min(int(limit), 500))
        ordered_stmt = stmt.order_by(
            OutboxEventModel.created_at.desc(), OutboxEventModel.id.asc()
        ).limit(safe_limit)

        def _query(active_conn: Connection) -> list[dict[str, Any]]:
            models = orm_session(active_conn).scalars(ordered_stmt).all()
            return [_serialize_outbox(m) for m in models]

        if sa_conn is not None:
            return _query(sa_conn)
        with company_read_only_session(ctx) as session_conn:
            return _query(session_conn)

    def list_outbox_by_request_id(
        self,
        ctx: CompanyContext,
        request_id: str,
        *,
        limit: int = 200,
        conn: TransactionHandle | None = None,
    ) -> list[dict[str, Any]]:
        sa_conn = narrow_connection(conn)
        clean_req = request_id.strip()
        if not clean_req:
            return []
        safe_limit = max(1, min(int(limit), 500))
        ordered_stmt = (
            select(OutboxEventModel)
            .where(OutboxEventModel.request_id == clean_req)
            .order_by(OutboxEventModel.created_at.asc(), OutboxEventModel.id.asc())
            .limit(safe_limit)
        )

        def _query(active_conn: Connection) -> list[dict[str, Any]]:
            models = orm_session(active_conn).scalars(ordered_stmt).all()
            return [_serialize_outbox(m) for m in models]

        if sa_conn is not None:
            return _query(sa_conn)
        with company_read_only_session(ctx) as session_conn:
            return _query(session_conn)

    def relay_pending_events(
        self,
        ctx: CompanyContext,
        mail: MailPort,
        max_batch: int = 50,
        retry_backoff_seconds: int = 0,
        target_event_id: str | None = None,
    ) -> dict[str, int]:
        relayed_count = 0
        failed_count = 0
        dead_lettered_count = 0
        backoff_secs = max(0, int(retry_backoff_seconds))
        attempted_ids: list[UUID] = []

        target_uuid: UUID | None = None
        if target_event_id is not None and str(target_event_id).strip() != "":
            try:
                target_uuid = UUID(str(target_event_id))
            except ValueError:
                return {
                    "relayed_count": 0,
                    "failed_count": 0,
                    "dead_lettered_count": 0,
                }

        iterations = 1 if target_uuid is not None else max(0, int(max_batch))
        for _ in range(iterations):
            # 1. Short-lived claim transaction: lock 1 pending row and mark 'processing'
            with company_session(ctx) as conn:
                db = orm_session(conn)
                claim_stmt = select(OutboxEventModel).where(
                    OutboxEventModel.status == "pending",
                    OutboxEventModel.available_at <= func.now(),
                )
                if target_uuid is not None:
                    claim_stmt = claim_stmt.where(OutboxEventModel.id == target_uuid)
                else:
                    if attempted_ids:
                        claim_stmt = claim_stmt.where(OutboxEventModel.id.notin_(attempted_ids))
                    claim_stmt = claim_stmt.order_by(OutboxEventModel.created_at.asc())

                claimed = db.scalar(claim_stmt.limit(1).with_for_update(skip_locked=True))
                if claimed is None:
                    break

                row_id = claimed.id
                event_type = str(claimed.event_type)
                payload = dict(claimed.payload_json) if claimed.payload_json else {}
                attempts = int(claimed.attempts)
                max_attempts = int(claimed.max_attempts)
                event_request_id = claimed.request_id

                db.execute(
                    update(OutboxEventModel)
                    .where(OutboxEventModel.id == row_id)
                    .values(status="processing")
                )

            attempted_ids.append(row_id)

            # 2. Perform SMTP network I/O completely OUTSIDE any database transaction
            with bind_request_context(
                request_id=event_request_id or get_request_id(),
                company_slug=ctx.slug,
            ):
                delivery_error: str | None = None
                try:
                    if event_type.startswith("email."):
                        res = mail.send_email(
                            to_email=str(payload["to_email"]),
                            subject=str(payload["subject"]),
                            body_text=str(payload["body_text"]),
                        )
                        if isinstance(res, dict) and res.get("delivered") is False:
                            raise RuntimeError(str(res.get("error") or "Email delivery failed"))
                except Exception as exc:
                    delivery_error = str(exc)[:400]

                # 3. Short-lived finalize tx: mark 'sent', 'pending' (retry), or 'dead_lettered'
                with company_session(ctx) as conn:
                    db = orm_session(conn)
                    if delivery_error is None:
                        db.execute(
                            update(OutboxEventModel)
                            .where(OutboxEventModel.id == row_id)
                            .values(
                                status="sent",
                                attempts=OutboxEventModel.attempts + 1,
                                last_error="",
                                processed_at=func.now(),
                            )
                        )
                        relayed_count += 1
                    else:
                        next_attempts = attempts + 1
                        if next_attempts >= max_attempts:
                            db.execute(
                                update(OutboxEventModel)
                                .where(OutboxEventModel.id == row_id)
                                .values(
                                    status="dead_lettered",
                                    attempts=next_attempts,
                                    last_error=delivery_error,
                                    processed_at=func.now(),
                                )
                            )
                            dead_lettered_count += 1
                        elif backoff_secs > 0:
                            db.execute(
                                update(OutboxEventModel)
                                .where(OutboxEventModel.id == row_id)
                                .values(
                                    status="pending",
                                    attempts=next_attempts,
                                    last_error=delivery_error,
                                    available_at=func.now()
                                    + func.make_interval(0, 0, 0, 0, 0, 0, backoff_secs),
                                )
                            )
                            failed_count += 1
                        else:
                            db.execute(
                                update(OutboxEventModel)
                                .where(OutboxEventModel.id == row_id)
                                .values(
                                    status="pending",
                                    attempts=next_attempts,
                                    last_error=delivery_error,
                                    available_at=func.now(),
                                )
                            )
                            failed_count += 1

        return {
            "relayed_count": relayed_count,
            "failed_count": failed_count,
            "dead_lettered_count": dead_lettered_count,
        }
