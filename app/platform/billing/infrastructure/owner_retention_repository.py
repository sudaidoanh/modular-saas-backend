from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from app.platform.billing.domain.rules import (
    ensure_utc_datetime,
    evaluate_retention_countdown,
)
from app.platform.companies.public import (
    list_expired_company_purges,
    list_expired_module_purges,
    list_pending_company_warnings,
    list_pending_module_warnings,
    lock_and_verify_company_purge,
    lock_and_verify_module_purge,
    mark_company_purged,
    mark_company_warning_sent,
    mark_module_purged,
    mark_module_warning_sent,
)
from app.shared_kernel.domain.constants import DB_OWNER_ROLE, ModuleKey
from app.shared_kernel.domain.ports import MailPort
from app.shared_kernel.domain.rules import RETENTION_WARNING_DAYS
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
        ref = ensure_utc_datetime(as_of) if as_of is not None else datetime.now(UTC)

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
            warn_mod_candidates = list_pending_module_warnings(ref, warning_cutoff, conn=conn)
            warn_plan_candidates = list_pending_company_warnings(ref, warning_cutoff, conn=conn)

        # Phase 2: Send warning emails OUTSIDE any DB transaction; only stamp delivered rows
        delivered_mod_ids: list[UUID] = []
        delivered_plan_ids: list[UUID] = []

        if mail is not None:
            for row in warn_mod_candidates:
                countdown = evaluate_retention_countdown(row["purge_after"], ref)
                if not countdown.in_warning_window:
                    continue
                days_left = countdown.days_remaining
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
                    delivered_mod_ids.append(UUID(str(row["id"])))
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
                countdown = evaluate_retention_countdown(row["purge_after"], ref)
                if not countdown.in_warning_window:
                    continue
                days_left = countdown.days_remaining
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
                    delivered_plan_ids.append(UUID(str(row["id"])))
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
                    mark_module_warning_sent(mod_sub_id, ref, conn=conn)
                for plan_sub_id in delivered_plan_ids:
                    mark_company_warning_sent(plan_sub_id, ref, conn=conn)

        # Phase 3: Purge expired modules & company plans inside owner_transaction() (no SMTP I/O)
        post_purge_emails: list[tuple[str, str, str]] = []
        with owner_transaction() as conn:
            expired_mod_rows = list_expired_module_purges(ref, conn=conn)
            sorted_expired_mods = sorted(
                expired_mod_rows,
                key=lambda r: _PURGE_ORDER_RANK.get(str(r["module_code"]), 99),
            )
            for mod_row in sorted_expired_mods:
                mcode = str(mod_row["module_code"])
                schema_name = str(mod_row["schema_name"])
                company_id = UUID(str(mod_row["company_id"]))
                mod_sub_id = UUID(str(mod_row["id"]))

                # Lock company subscription first (consistent lock ordering with company repo)
                if not lock_and_verify_module_purge(company_id, mod_sub_id, ref, conn=conn):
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

                mark_module_purged(company_id, mod_sub_id, conn=conn)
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

            expired_plan_rows = list_expired_company_purges(ref, conn=conn)
            for plan_row in expired_plan_rows:
                company_id = UUID(str(plan_row["company_id"]))
                sub_id = UUID(str(plan_row["id"]))
                schema_name = str(plan_row["schema_name"])
                if not lock_and_verify_company_purge(sub_id, ref, conn=conn):
                    continue
                drop_company_schema(conn, schema_name)
                mark_company_purged(company_id, sub_id, conn=conn)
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
