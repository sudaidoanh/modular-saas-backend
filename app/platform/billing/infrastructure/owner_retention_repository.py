from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import text

from app.shared_kernel.domain.constants import DB_OWNER_ROLE, ModuleKey
from app.shared_kernel.domain.ports import MailPort
from app.shared_kernel.domain.rules import RETENTION_WARNING_DAYS, days_remaining_until
from app.shared_kernel.infrastructure.db.alembic_runner import (
    downgrade_schema,
    get_alembic_revisions,
)
from app.shared_kernel.infrastructure.db.company_ddl import (
    MODULE_PROVISION_ORDER,
    MODULE_TABLE_GROUPS,
    drop_company_module_tables,
    drop_company_schema,
)
from app.shared_kernel.infrastructure.db.session import owner_advisory_lock, owner_transaction

logger = logging.getLogger(__name__)

_PURGE_ORDER_RANK: dict[str, int] = {
    mk.value: idx for idx, mk in enumerate(reversed(MODULE_PROVISION_ORDER))
}


def _ensure_utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def _safe_send_email(
    mail: MailPort | None,
    *,
    to_email: str,
    subject: str,
    body_text: str,
) -> dict[str, Any] | None:
    if mail is None:
        return None
    try:
        return mail.send_email(to_email=to_email, subject=subject, body_text=body_text)
    except Exception as exc:
        logger.warning("Failed to send retention notification email to %s", to_email, exc_info=True)
        return {"delivered": False, "to": to_email, "subject": subject, "error": str(exc)}


class SqlAlchemyOwnerRetentionRepository:
    """DB-owner (msb_owner) retention warning mailer and expired table/schema purge worker."""

    def run_retention_sweep(
        self,
        as_of: datetime | None = None,
        mail: MailPort | None = None,
    ) -> dict[str, Any]:
        ref = _ensure_utc(as_of) if as_of is not None else datetime.now(UTC)

        with owner_advisory_lock("msb_retention_sweep") as acquired:
            if not acquired:
                logger.info(
                    "Skipping retention sweep: advisory lock 'msb_retention_sweep' "
                    "is already held by another worker."
                )
                return {
                    "as_of": ref.isoformat(),
                    "executed_by_role": DB_OWNER_ROLE,
                    "skipped_locked": True,
                    "warnings_sent_count": 0,
                    "warnings_sent": [],
                    "modules_purged_count": 0,
                    "modules_purged": [],
                    "companies_purged_count": 0,
                    "companies_purged": [],
                }
            return self._run_retention_sweep_locked(ref=ref, mail=mail)

    def _run_retention_sweep_locked(
        self,
        *,
        ref: datetime,
        mail: MailPort | None = None,
    ) -> dict[str, Any]:
        warning_cutoff = ref + timedelta(days=RETENTION_WARNING_DAYS)

        warnings_sent: list[dict[str, Any]] = []
        modules_purged: list[dict[str, Any]] = []
        companies_purged: list[dict[str, Any]] = []

        # Phase 1: Query 7-day warning candidates inside a short read transaction (no SMTP I/O)
        with owner_transaction() as conn:
            warn_mod_candidates = [
                dict(r)
                for r in conn.execute(
                    text(
                        "SELECT cms.id, cms.company_id, cms.module_code, cms.purge_after, "
                        "c.slug, c.name AS company_name, c.owner_email, mc.name AS module_name "
                        "FROM public.company_module_subscriptions cms "
                        "JOIN public.companies c ON c.id = cms.company_id "
                        "JOIN public.company_subscriptions s ON s.company_id = c.id "
                        "JOIN public.module_catalog mc ON mc.code = cms.module_code "
                        "WHERE cms.status = 'pending_deletion' "
                        "AND cms.warning_email_sent_at IS NULL "
                        "AND cms.purge_after IS NOT NULL "
                        "AND cms.purge_after > :ref_t "
                        "AND cms.purge_after <= :warn_t "
                        "AND c.status <> 'purged' "
                        "AND NOT ("
                        "    s.status = 'pending_deletion' "
                        "    AND s.purge_after IS NOT NULL "
                        "    AND s.purge_after <= :ref_plan_t"
                        ") "
                        "ORDER BY cms.purge_after ASC"
                    ),
                    {"ref_t": ref, "warn_t": warning_cutoff, "ref_plan_t": ref},
                )
                .mappings()
                .all()
            ]
            warn_plan_candidates = [
                dict(r)
                for r in conn.execute(
                    text(
                        "SELECT s.id, s.company_id, s.plan_code, s.purge_after, "
                        "c.slug, c.name AS company_name, c.owner_email, p.name AS plan_name "
                        "FROM public.company_subscriptions s "
                        "JOIN public.companies c ON c.id = s.company_id "
                        "JOIN public.plans p ON p.code = s.plan_code "
                        "WHERE s.status = 'pending_deletion' "
                        "AND s.warning_email_sent_at IS NULL "
                        "AND s.purge_after IS NOT NULL "
                        "AND s.purge_after > :ref_t "
                        "AND s.purge_after <= :warn_t "
                        "AND c.status <> 'purged' "
                        "ORDER BY s.purge_after ASC"
                    ),
                    {"ref_t": ref, "warn_t": warning_cutoff},
                )
                .mappings()
                .all()
            ]

        # Phase 2: Send warning emails OUTSIDE any DB transaction; only stamp delivered rows
        delivered_mod_ids: list[Any] = []
        delivered_plan_ids: list[Any] = []

        if mail is not None:
            for row in warn_mod_candidates:
                days_left = days_remaining_until(row["purge_after"], ref)
                subject = (
                    f"[Action Required] {row['company_name']}: Module '{row['module_name']}' "
                    f"data will be permanently purged in {days_left} day(s)"
                )
                body_text = (
                    f"Your cancelled module '{row['module_name']}' ({row['module_code']}) for "
                    f"{row['company_name']} ({row['slug']}) is scheduled for permanent data purge "
                    f"on {row['purge_after'].isoformat()} ({days_left} day(s) remaining).\n"
                    "Restore the module from Admin -> Subscription & Billing before that date "
                    "to keep all existing tables and records intact.\n"
                )
                mail_res = _safe_send_email(
                    mail,
                    to_email=str(row["owner_email"]),
                    subject=subject,
                    body_text=body_text,
                )
                if mail_res is not None and mail_res.get("delivered") is True:
                    delivered_mod_ids.append(row["id"])
                    warnings_sent.append(
                        {
                            "scope": "module",
                            "company_slug": str(row["slug"]),
                            "target_code": str(row["module_code"]),
                            "owner_email": str(row["owner_email"]),
                            "days_remaining": days_left,
                            "purge_after": row["purge_after"].isoformat(),
                        }
                    )

            for row in warn_plan_candidates:
                days_left = days_remaining_until(row["purge_after"], ref)
                subject = (
                    f"[Action Required] Workspace '{row['company_name']}' ({row['plan_name']}) "
                    f"will be permanently purged in {days_left} day(s)"
                )
                body_text = (
                    f"Your cancelled subscription plan '{row['plan_name']}' for "
                    f"{row['company_name']} ({row['slug']}) is scheduled for permanent schema "
                    f"purge on {row['purge_after'].isoformat()} ({days_left} day(s) remaining).\n"
                    "Restore your plan from Admin -> Subscription & Billing before that date.\n"
                )
                mail_res = _safe_send_email(
                    mail,
                    to_email=str(row["owner_email"]),
                    subject=subject,
                    body_text=body_text,
                )
                if mail_res is not None and mail_res.get("delivered") is True:
                    delivered_plan_ids.append(row["id"])
                    warnings_sent.append(
                        {
                            "scope": "plan",
                            "company_slug": str(row["slug"]),
                            "target_code": str(row["plan_code"]),
                            "owner_email": str(row["owner_email"]),
                            "days_remaining": days_left,
                            "purge_after": row["purge_after"].isoformat(),
                        }
                    )

        if delivered_mod_ids or delivered_plan_ids:
            with owner_transaction() as conn:
                for mod_sub_id in delivered_mod_ids:
                    conn.execute(
                        text(
                            "UPDATE public.company_module_subscriptions "
                            "SET warning_email_sent_at = :sent_at "
                            "WHERE id = :id AND warning_email_sent_at IS NULL"
                        ),
                        {"sent_at": ref, "id": mod_sub_id},
                    )
                for plan_sub_id in delivered_plan_ids:
                    conn.execute(
                        text(
                            "UPDATE public.company_subscriptions "
                            "SET warning_email_sent_at = :sent_at "
                            "WHERE id = :id AND warning_email_sent_at IS NULL"
                        ),
                        {"sent_at": ref, "id": plan_sub_id},
                    )

        # Phase 3: Purge expired modules & company plans inside owner_transaction() (no SMTP I/O)
        post_purge_emails: list[tuple[str, str, str]] = []
        with owner_transaction() as conn:
            expired_mod_rows = (
                conn.execute(
                    text(
                        "SELECT cms.id, cms.company_id, cms.module_code, "
                        "c.slug, c.name AS company_name, c.schema_name, c.owner_email, "
                        "mc.name AS module_name "
                        "FROM public.company_module_subscriptions cms "
                        "JOIN public.companies c ON c.id = cms.company_id "
                        "JOIN public.module_catalog mc ON mc.code = cms.module_code "
                        "WHERE cms.status = 'pending_deletion' "
                        "AND cms.purge_after IS NOT NULL "
                        "AND cms.purge_after <= :ref_t"
                    ),
                    {"ref_t": ref},
                )
                .mappings()
                .all()
            )
            sorted_expired_mods = sorted(
                expired_mod_rows,
                key=lambda r: _PURGE_ORDER_RANK.get(str(r["module_code"]), 99),
            )
            for mod_row in sorted_expired_mods:
                mcode = str(mod_row["module_code"])
                schema_name = str(mod_row["schema_name"])
                company_id = UUID(str(mod_row["company_id"]))
                # Lock company subscription first (consistent lock ordering with company repo)
                sub_lock = (
                    conn.execute(
                        text(
                            "SELECT id, status FROM public.company_subscriptions "
                            "WHERE company_id = :cid FOR UPDATE"
                        ),
                        {"cid": company_id},
                    )
                    .mappings()
                    .first()
                )
                if not sub_lock or str(sub_lock["status"]) == "purged":
                    continue
                locked_mod = (
                    conn.execute(
                        text(
                            "SELECT id, status, purge_after "
                            "FROM public.company_module_subscriptions "
                            "WHERE id = :id "
                            "AND status = 'pending_deletion' "
                            "AND purge_after IS NOT NULL "
                            "AND purge_after <= :ref_t "
                            "FOR UPDATE"
                        ),
                        {"id": mod_row["id"], "ref_t": ref},
                    )
                    .mappings()
                    .first()
                )
                if not locked_mod:
                    continue
                module_key = ModuleKey(mcode)
                applied_revs = get_alembic_revisions(conn, schema_name)
                if any(rev.startswith(f"mod_{mcode}_") for rev in applied_revs):
                    downgrade_schema(
                        conn,
                        "company",
                        f"module_{mcode}@base",
                        schema_name=schema_name,
                    )
                    dropped = list(reversed(MODULE_TABLE_GROUPS[module_key]))
                else:
                    dropped = drop_company_module_tables(conn, schema_name, module_key)
                conn.execute(
                    text(
                        "UPDATE public.company_module_subscriptions "
                        "SET status = 'purged', version_lock = version_lock + 1 "
                        "WHERE id = :id"
                    ),
                    {"id": mod_row["id"]},
                )
                active_codes = [
                    str(c)
                    for c in conn.execute(
                        text(
                            "SELECT module_code FROM public.company_module_subscriptions "
                            "WHERE company_id = :cid AND status = 'active' "
                            "ORDER BY module_code ASC"
                        ),
                        {"cid": company_id},
                    )
                    .scalars()
                    .all()
                ]
                conn.execute(
                    text(
                        "UPDATE public.company_subscriptions "
                        "SET enabled_modules = CAST(:mods AS jsonb), updated_at = NOW() "
                        "WHERE company_id = :cid"
                    ),
                    {"mods": json.dumps(active_codes), "cid": company_id},
                )
                post_purge_emails.append(
                    (
                        str(mod_row["owner_email"]),
                        f"[Retention Complete] Module '{mod_row['module_name']}' data purged",
                        (
                            f"Retention period expired for module "
                            f"'{mod_row['module_name']}' ({mcode}) "
                            f"on {mod_row['company_name']} ({mod_row['slug']}). "
                            f"Dropped tables: {', '.join(dropped)}.\n"
                        ),
                    )
                )
                modules_purged.append(
                    {
                        "company_slug": str(mod_row["slug"]),
                        "module_code": mcode,
                        "dropped_tables": dropped,
                        "executed_by_role": DB_OWNER_ROLE,
                    }
                )

            expired_plan_rows = (
                conn.execute(
                    text(
                        "SELECT s.id, s.company_id, s.plan_code, "
                        "c.slug, c.name AS company_name, c.schema_name, c.owner_email "
                        "FROM public.company_subscriptions s "
                        "JOIN public.companies c ON c.id = s.company_id "
                        "WHERE s.status = 'pending_deletion' "
                        "AND s.purge_after IS NOT NULL "
                        "AND s.purge_after <= :ref_t"
                    ),
                    {"ref_t": ref},
                )
                .mappings()
                .all()
            )
            for plan_row in expired_plan_rows:
                company_id = UUID(str(plan_row["company_id"]))
                schema_name = str(plan_row["schema_name"])
                locked_plan = (
                    conn.execute(
                        text(
                            "SELECT id, status, purge_after "
                            "FROM public.company_subscriptions "
                            "WHERE id = :id "
                            "AND status = 'pending_deletion' "
                            "AND purge_after IS NOT NULL "
                            "AND purge_after <= :ref_t "
                            "FOR UPDATE"
                        ),
                        {"id": plan_row["id"], "ref_t": ref},
                    )
                    .mappings()
                    .first()
                )
                if not locked_plan:
                    continue
                drop_company_schema(conn, schema_name)
                conn.execute(
                    text(
                        "UPDATE public.company_subscriptions "
                        "SET status = 'purged', enabled_modules = '[]'::jsonb, updated_at = NOW() "
                        "WHERE id = :id"
                    ),
                    {"id": plan_row["id"]},
                )
                conn.execute(
                    text(
                        "UPDATE public.company_module_subscriptions "
                        "SET status = 'purged', version_lock = version_lock + 1 "
                        "WHERE company_id = :cid AND status <> 'purged'"
                    ),
                    {"cid": company_id},
                )
                conn.execute(
                    text(
                        "UPDATE public.companies "
                        "SET status = 'purged', version_lock = version_lock + 1 "
                        "WHERE id = :cid"
                    ),
                    {"cid": company_id},
                )
                post_purge_emails.append(
                    (
                        str(plan_row["owner_email"]),
                        f"[Retention Complete] Workspace '{plan_row['company_name']}' purged",
                        (
                            f"Retention period expired for workspace "
                            f"'{plan_row['company_name']}' "
                            f"({plan_row['slug']}). Isolated schema '{schema_name}' "
                            "has been dropped.\n"
                        ),
                    )
                )
                companies_purged.append(
                    {
                        "company_slug": str(plan_row["slug"]),
                        "schema_name": schema_name,
                        "executed_by_role": DB_OWNER_ROLE,
                    }
                )

        # Phase 4: Send post-purge confirmation emails OUTSIDE DDL transaction
        for to_email, subject, body_text in post_purge_emails:
            _safe_send_email(mail, to_email=to_email, subject=subject, body_text=body_text)

        return {
            "as_of": ref.isoformat(),
            "executed_by_role": DB_OWNER_ROLE,
            "warnings_sent_count": len(warnings_sent),
            "warnings_sent": warnings_sent,
            "modules_purged_count": len(modules_purged),
            "modules_purged": modules_purged,
            "companies_purged_count": len(companies_purged),
            "companies_purged": companies_purged,
        }
