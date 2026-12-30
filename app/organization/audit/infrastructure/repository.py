from __future__ import annotations

import json
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Connection, event, text

from app.shared_kernel.domain.exceptions import ValidationError
from app.shared_kernel.domain.ports import MailPort
from app.shared_kernel.domain.value_objects import CompanyContext
from app.shared_kernel.infrastructure.db.session import company_session
from app.shared_kernel.infrastructure.realtime.dynamic_outbox_queue import dynamic_outbox_queue


def _parse_uuid(value: str, field_name: str) -> UUID:
    try:
        return UUID(value)
    except ValueError as exc:
        raise ValidationError(f"Invalid {field_name}: '{value}'") from exc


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
    ) -> dict[str, Any]:
        log_id = uuid4()
        row = (
            conn.execute(
                text(
                    "INSERT INTO audit_logs "
                    "(id, company_id, branch_id, actor_email, actor_role, action, "
                    "resource_type, resource_id, metadata_json) "
                    "VALUES (:id, :cid, :bid, :actor_email, :actor_role, :action, "
                    ":rtype, :rid, CAST(:meta AS jsonb)) "
                    "RETURNING id, branch_id, actor_email, actor_role, action, "
                    "resource_type, resource_id, metadata_json, created_at"
                ),
                {
                    "id": log_id,
                    "cid": ctx.company_id,
                    "bid": branch_id,
                    "actor_email": actor_email.strip(),
                    "actor_role": actor_role.strip(),
                    "action": action.strip(),
                    "rtype": resource_type.strip(),
                    "rid": resource_id.strip(),
                    "meta": json.dumps(metadata or {}),
                },
            )
            .mappings()
            .one()
        )
        return {
            "id": str(row["id"]),
            "branch_id": str(row["branch_id"]) if row["branch_id"] else None,
            "actor_email": str(row["actor_email"]),
            "actor_role": str(row["actor_role"]),
            "action": str(row["action"]),
            "resource_type": str(row["resource_type"]),
            "resource_id": str(row["resource_id"]),
            "metadata": dict(row["metadata_json"]) if row["metadata_json"] else {},
            "created_at": row["created_at"].isoformat(),
        }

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
        conn: Connection | None = None,
    ) -> dict[str, Any]:
        if conn is not None:
            return self._insert_audit_row(
                conn,
                ctx,
                actor_email=actor_email,
                actor_role=actor_role,
                action=action,
                resource_type=resource_type,
                resource_id=resource_id,
                metadata=metadata,
                branch_id=branch_id,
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
            )

    def list_logs_paginated(
        self,
        ctx: CompanyContext,
        branch_id: str | None = None,
        q: str | None = None,
        action: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        from_clause = "FROM audit_logs al LEFT JOIN branches b ON b.id = al.branch_id "
        where_clauses = ["1=1"]
        params: dict[str, Any] = {}

        if branch_id:
            where_clauses.append("al.branch_id = :bid")
            params["bid"] = _parse_uuid(branch_id, "branch_id")

        clean_action = action.strip() if action else ""
        if clean_action:
            where_clauses.append("al.action = :action_val")
            params["action_val"] = clean_action

        clean_q = q.strip() if q else ""
        if clean_q:
            pattern = f"%{clean_q}%"
            where_clauses.append(
                "(al.actor_email ILIKE :q_actor OR al.action ILIKE :q_action "
                "OR al.resource_type ILIKE :q_rtype OR al.resource_id ILIKE :q_rid)"
            )
            params["q_actor"] = pattern
            params["q_action"] = pattern
            params["q_rtype"] = pattern
            params["q_rid"] = pattern

        where_sql = "WHERE " + " AND ".join(where_clauses)
        offset = (page - 1) * page_size

        with company_session(ctx) as conn:
            total = int(
                conn.execute(text(f"SELECT COUNT(*) {from_clause}{where_sql}"), params).scalar_one()
            )
            rows = (
                conn.execute(
                    text(
                        "SELECT al.id, al.branch_id, b.name AS branch_name, al.actor_email, "
                        "al.actor_role, al.action, al.resource_type, al.resource_id, "
                        f"al.metadata_json, al.created_at {from_clause}{where_sql} "
                        "ORDER BY al.created_at DESC, al.id ASC "
                        "LIMIT :limit_val OFFSET :offset_val"
                    ),
                    {**params, "limit_val": page_size, "offset_val": offset},
                )
                .mappings()
                .all()
            )
            items = [
                {
                    "id": str(r["id"]),
                    "branch_id": str(r["branch_id"]) if r["branch_id"] else None,
                    "branch_name": str(r["branch_name"]) if r["branch_name"] else None,
                    "actor_email": str(r["actor_email"]),
                    "actor_role": str(r["actor_role"]),
                    "action": str(r["action"]),
                    "resource_type": str(r["resource_type"]),
                    "resource_id": str(r["resource_id"]),
                    "metadata": dict(r["metadata_json"]) if r["metadata_json"] else {},
                    "created_at": r["created_at"].isoformat(),
                }
                for r in rows
            ]
            return items, total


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
    ) -> dict[str, Any]:
        if max_attempts <= 0:
            raise ValidationError("max_attempts must be greater than zero")
        event_id = uuid4()
        row = (
            conn.execute(
                text(
                    "INSERT INTO outbox_events "
                    "(id, company_id, aggregate_type, aggregate_id, event_type, "
                    "payload_json, status, attempts, max_attempts) "
                    "VALUES (:id, :cid, :agg_type, :agg_id, :ev_type, "
                    "CAST(:payload AS jsonb), 'pending', 0, :max_att) "
                    "RETURNING id, aggregate_type, aggregate_id, event_type, payload_json, "
                    "status, attempts, max_attempts, last_error, available_at, processed_at, "
                    "created_at"
                ),
                {
                    "id": event_id,
                    "cid": ctx.company_id,
                    "agg_type": aggregate_type.strip(),
                    "agg_id": aggregate_id.strip(),
                    "ev_type": event_type.strip(),
                    "payload": json.dumps(payload),
                    "max_att": int(max_attempts),
                },
            )
            .mappings()
            .one()
        )
        return {
            "id": str(row["id"]),
            "aggregate_type": str(row["aggregate_type"]),
            "aggregate_id": str(row["aggregate_id"]),
            "event_type": str(row["event_type"]),
            "payload": dict(row["payload_json"]) if row["payload_json"] else {},
            "status": str(row["status"]),
            "attempts": int(row["attempts"]),
            "max_attempts": int(row["max_attempts"]),
            "last_error": str(row["last_error"]),
            "available_at": row["available_at"].isoformat(),
            "processed_at": row["processed_at"].isoformat() if row["processed_at"] else None,
            "created_at": row["created_at"].isoformat(),
        }

    @staticmethod
    def _schedule_post_commit_dispatch(conn: Connection, company_slug: str, event_id: str) -> None:
        pending = conn.info.get("pending_outbox_dispatches")
        if isinstance(pending, list):
            pending.append((company_slug, event_id))
            return

        def _on_commit(_committed_conn: Connection) -> None:
            dynamic_outbox_queue.dispatch_if_enabled(company_slug, event_id)

        event.listen(conn, "commit", _on_commit, once=True)

    def enqueue_event(
        self,
        ctx: CompanyContext,
        aggregate_type: str,
        aggregate_id: str,
        event_type: str,
        payload: dict[str, Any],
        max_attempts: int = 3,
        conn: Connection | None = None,
    ) -> dict[str, Any]:
        if conn is not None:
            row = self._insert_outbox_row(
                conn,
                ctx,
                aggregate_type=aggregate_type,
                aggregate_id=aggregate_id,
                event_type=event_type,
                payload=payload,
                max_attempts=max_attempts,
            )
            self._schedule_post_commit_dispatch(conn, ctx.slug, str(row["id"]))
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
            )
            self._schedule_post_commit_dispatch(session_conn, ctx.slug, str(row["id"]))
            return row

    def list_events_paginated(
        self,
        ctx: CompanyContext,
        status: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        where_clauses = ["1=1"]
        params: dict[str, Any] = {}
        clean_status = status.strip() if status else ""
        if clean_status:
            where_clauses.append("status = :st_val")
            params["st_val"] = clean_status

        where_sql = "WHERE " + " AND ".join(where_clauses)
        offset = (page - 1) * page_size

        with company_session(ctx) as conn:
            total = int(
                conn.execute(
                    text(f"SELECT COUNT(*) FROM outbox_events {where_sql}"), params
                ).scalar_one()
            )
            rows = (
                conn.execute(
                    text(
                        "SELECT id, aggregate_type, aggregate_id, event_type, payload_json, "
                        "status, attempts, max_attempts, last_error, available_at, processed_at, "
                        f"created_at FROM outbox_events {where_sql} "
                        "ORDER BY created_at DESC, id ASC "
                        "LIMIT :limit_val OFFSET :offset_val"
                    ),
                    {**params, "limit_val": page_size, "offset_val": offset},
                )
                .mappings()
                .all()
            )
            items = [
                {
                    "id": str(r["id"]),
                    "aggregate_type": str(r["aggregate_type"]),
                    "aggregate_id": str(r["aggregate_id"]),
                    "event_type": str(r["event_type"]),
                    "payload": dict(r["payload_json"]) if r["payload_json"] else {},
                    "status": str(r["status"]),
                    "attempts": int(r["attempts"]),
                    "max_attempts": int(r["max_attempts"]),
                    "last_error": str(r["last_error"]),
                    "available_at": r["available_at"].isoformat(),
                    "processed_at": r["processed_at"].isoformat() if r["processed_at"] else None,
                    "created_at": r["created_at"].isoformat(),
                }
                for r in rows
            ]
            return items, total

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
        if target_event_id:
            try:
                target_uuid = UUID(str(target_event_id))
            except ValueError:
                target_uuid = None

        iterations = 1 if target_uuid is not None else max(0, int(max_batch))
        for _ in range(iterations):
            # 1. Short-lived claim transaction: lock 1 pending row and mark 'processing'
            with company_session(ctx) as conn:
                if target_uuid is not None:
                    row = (
                        conn.execute(
                            text(
                                "SELECT id, aggregate_type, aggregate_id, event_type, "
                                "payload_json, attempts, max_attempts "
                                "FROM outbox_events "
                                "WHERE id = :target_id AND status = 'pending' "
                                "AND available_at <= NOW() "
                                "LIMIT 1 "
                                "FOR UPDATE SKIP LOCKED"
                            ),
                            {"target_id": target_uuid},
                        )
                        .mappings()
                        .first()
                    )
                elif attempted_ids:
                    row = (
                        conn.execute(
                            text(
                                "SELECT id, aggregate_type, aggregate_id, event_type, "
                                "payload_json, attempts, max_attempts "
                                "FROM outbox_events "
                                "WHERE status = 'pending' AND available_at <= NOW() "
                                "AND NOT (id = ANY(:seen_ids)) "
                                "ORDER BY created_at ASC "
                                "LIMIT 1 "
                                "FOR UPDATE SKIP LOCKED"
                            ),
                            {"seen_ids": attempted_ids},
                        )
                        .mappings()
                        .first()
                    )
                else:
                    row = (
                        conn.execute(
                            text(
                                "SELECT id, aggregate_type, aggregate_id, event_type, "
                                "payload_json, attempts, max_attempts "
                                "FROM outbox_events "
                                "WHERE status = 'pending' AND available_at <= NOW() "
                                "ORDER BY created_at ASC "
                                "LIMIT 1 "
                                "FOR UPDATE SKIP LOCKED"
                            )
                        )
                        .mappings()
                        .first()
                    )
                if not row:
                    break

                row_id = row["id"]
                event_type = str(row["event_type"])
                payload = dict(row["payload_json"]) if row["payload_json"] else {}
                attempts = int(row["attempts"])
                max_attempts = int(row["max_attempts"])

                conn.execute(
                    text("UPDATE outbox_events SET status = 'processing' WHERE id = :ev_id"),
                    {"ev_id": row_id},
                )

            attempted_ids.append(row_id)

            # 2. Perform SMTP network I/O completely OUTSIDE any database transaction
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
                if delivery_error is None:
                    conn.execute(
                        text(
                            "UPDATE outbox_events "
                            "SET status = 'sent', attempts = attempts + 1, "
                            "last_error = '', processed_at = NOW() "
                            "WHERE id = :ev_id"
                        ),
                        {"ev_id": row_id},
                    )
                    relayed_count += 1
                else:
                    next_attempts = attempts + 1
                    if next_attempts >= max_attempts:
                        conn.execute(
                            text(
                                "UPDATE outbox_events "
                                "SET status = 'dead_lettered', attempts = :next_att, "
                                "last_error = :err_msg, processed_at = NOW() "
                                "WHERE id = :ev_id"
                            ),
                            {
                                "next_att": next_attempts,
                                "err_msg": delivery_error,
                                "ev_id": row_id,
                            },
                        )
                        dead_lettered_count += 1
                    elif backoff_secs > 0:
                        conn.execute(
                            text(
                                "UPDATE outbox_events "
                                "SET status = 'pending', attempts = :next_att, "
                                "last_error = :err_msg, "
                                "available_at = NOW() + make_interval(secs => :backoff_secs) "
                                "WHERE id = :ev_id"
                            ),
                            {
                                "next_att": next_attempts,
                                "err_msg": delivery_error,
                                "backoff_secs": backoff_secs,
                                "ev_id": row_id,
                            },
                        )
                        failed_count += 1
                    else:
                        conn.execute(
                            text(
                                "UPDATE outbox_events "
                                "SET status = 'pending', attempts = :next_att, "
                                "last_error = :err_msg, available_at = NOW() "
                                "WHERE id = :ev_id"
                            ),
                            {
                                "next_att": next_attempts,
                                "err_msg": delivery_error,
                                "ev_id": row_id,
                            },
                        )
                        failed_count += 1

        return {
            "relayed_count": relayed_count,
            "failed_count": failed_count,
            "dead_lettered_count": dead_lettered_count,
        }
