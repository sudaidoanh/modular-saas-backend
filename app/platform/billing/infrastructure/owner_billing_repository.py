from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import text

from app.platform.billing.infrastructure.repository import calculate_commission_cents
from app.shared_kernel.domain.constants import DB_OWNER_ROLE, ModuleKey
from app.shared_kernel.domain.ports import MailPort
from app.shared_kernel.domain.rules import add_calendar_months
from app.shared_kernel.domain.value_objects import CompanyContext
from app.shared_kernel.infrastructure.db.session import (
    owner_advisory_lock,
    owner_company_read_session,
    owner_transaction,
)

logger = logging.getLogger(__name__)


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
        logger.warning("Failed to send anniversary billing email to %s", to_email, exc_info=True)
        return {"delivered": False, "to": to_email, "subject": subject, "error": str(exc)}


class SqlAlchemyOwnerBillingRepository:
    """DB-owner (msb_owner) anniversary monthly billing aggregator & invoice generator."""

    def _aggregate_tenant_commerce_period(
        self,
        ctx: CompanyContext,
        period_start: datetime,
        period_end: datetime,
        commission_rate_bps: int,
    ) -> tuple[int, int, int, list[dict[str, Any]]]:
        with owner_company_read_session(ctx) as conn:
            orders_exists = (
                conn.execute(
                    text("SELECT to_regclass(:tbl_orders)"),
                    {"tbl_orders": f"{ctx.schema_name}.orders"},
                ).scalar_one()
                is not None
            )
            if not orders_exists:
                return 0, 0, 0, []

            refunds_exists = (
                conn.execute(
                    text("SELECT to_regclass(:tbl_refunds)"),
                    {"tbl_refunds": f"{ctx.schema_name}.order_refunds"},
                ).scalar_one()
                is not None
            )

            order_rows = (
                conn.execute(
                    text(
                        "SELECT o.branch_id, b.name AS branch_name, "
                        "COALESCE(SUM(o.total_cents), 0) AS gross_cents "
                        "FROM orders o "
                        "JOIN branches b ON b.id = o.branch_id "
                        "WHERE o.payment_status IN ('paid', 'partially_refunded', 'refunded') "
                        "AND o.created_at >= :p_start AND o.created_at < :p_end "
                        "GROUP BY o.branch_id, b.name"
                    ),
                    {"p_start": period_start, "p_end": period_end},
                )
                .mappings()
                .all()
            )

            refund_by_branch: dict[str, tuple[str, int]] = {}
            if refunds_exists:
                ref_rows = (
                    conn.execute(
                        text(
                            "SELECT r.branch_id, b.name AS branch_name, "
                            "COALESCE(SUM(r.amount_cents), 0) AS refund_cents "
                            "FROM order_refunds r "
                            "JOIN branches b ON b.id = r.branch_id "
                            "WHERE r.created_at >= :r_start AND r.created_at < :r_end "
                            "GROUP BY r.branch_id, b.name"
                        ),
                        {"r_start": period_start, "r_end": period_end},
                    )
                    .mappings()
                    .all()
                )
                for rr in ref_rows:
                    bkey = str(rr["branch_id"])
                    refund_by_branch[bkey] = (str(rr["branch_name"]), int(rr["refund_cents"]))

                # Also include unrecorded webhook refund deltas on orders updated in this period
                webhook_ref_rows = (
                    conn.execute(
                        text(
                            "SELECT o.branch_id, b.name AS branch_name, "
                            "COALESCE("
                            "    SUM("
                            "        GREATEST("
                            "            o.refunded_cents - COALESCE("
                            "                ("
                            "                    SELECT SUM(r.amount_cents) "
                            "                    FROM order_refunds r "
                            "                    WHERE r.order_id = o.id"
                            "                ), "
                            "                0"
                            "            ), "
                            "            0"
                            "        )"
                            "    ), "
                            "    0"
                            ") AS refund_cents "
                            "FROM orders o "
                            "JOIN branches b ON b.id = o.branch_id "
                            "WHERE o.refunded_cents > 0 "
                            "AND o.updated_at >= :wr_start AND o.updated_at < :wr_end "
                            "GROUP BY o.branch_id, b.name"
                        ),
                        {"wr_start": period_start, "wr_end": period_end},
                    )
                    .mappings()
                    .all()
                )
                for wr in webhook_ref_rows:
                    bkey = str(wr["branch_id"])
                    prev_name, prev_val = refund_by_branch.get(bkey, (str(wr["branch_name"]), 0))
                    refund_by_branch[bkey] = (prev_name, prev_val + int(wr["refund_cents"]))
            else:
                direct_ref_rows = (
                    conn.execute(
                        text(
                            "SELECT o.branch_id, b.name AS branch_name, "
                            "COALESCE(SUM(o.refunded_cents), 0) AS refund_cents "
                            "FROM orders o "
                            "JOIN branches b ON b.id = o.branch_id "
                            "WHERE o.refunded_cents > 0 "
                            "AND o.updated_at >= :wr_start AND o.updated_at < :wr_end "
                            "GROUP BY o.branch_id, b.name"
                        ),
                        {"wr_start": period_start, "wr_end": period_end},
                    )
                    .mappings()
                    .all()
                )
                for dr in direct_ref_rows:
                    bkey = str(dr["branch_id"])
                    refund_by_branch[bkey] = (str(dr["branch_name"]), int(dr["refund_cents"]))

        branch_map: dict[str, dict[str, Any]] = {}
        gross_total = 0
        for row in order_rows:
            bkey = str(row["branch_id"])
            g_cents = int(row["gross_cents"])
            gross_total += g_cents
            branch_map[bkey] = {
                "branch_id": bkey,
                "branch_name": str(row["branch_name"]) or "Branch",
                "gross_sales_cents": g_cents,
                "refunds_cents": 0,
            }

        refunds_total = 0
        for bkey, (bname, r_cents) in refund_by_branch.items():
            refunds_total += r_cents
            if bkey not in branch_map:
                branch_map[bkey] = {
                    "branch_id": bkey,
                    "branch_name": bname or "Branch",
                    "gross_sales_cents": 0,
                    "refunds_cents": 0,
                }
            branch_map[bkey]["refunds_cents"] += r_cents

        net_total = max(gross_total - refunds_total, 0)
        breakdown: list[dict[str, Any]] = []
        for entry in branch_map.values():
            b_net = max(int(entry["gross_sales_cents"]) - int(entry["refunds_cents"]), 0)
            breakdown.append(
                {
                    "branch_id": entry["branch_id"],
                    "branch_name": entry["branch_name"],
                    "net_sales_cents": b_net,
                    "commission_cents": calculate_commission_cents(b_net, commission_rate_bps),
                }
            )
        return gross_total, refunds_total, net_total, breakdown

    def run_anniversary_billing(
        self,
        as_of: datetime | None = None,
        mail: MailPort | None = None,
    ) -> list[dict[str, Any]]:
        ref = _ensure_utc(as_of) if as_of is not None else datetime.now(UTC)

        with owner_advisory_lock("msb_anniversary_billing") as acquired:
            if not acquired:
                logger.info(
                    "Skipping anniversary billing run: advisory lock 'msb_anniversary_billing' "
                    "is already held by another worker."
                )
                return []
            return self._run_anniversary_billing_locked(ref=ref, mail=mail)

    def _run_anniversary_billing_locked(
        self,
        *,
        ref: datetime,
        mail: MailPort | None = None,
    ) -> list[dict[str, Any]]:

        with owner_transaction() as conn:
            due_rows = (
                conn.execute(
                    text(
                        "SELECT c.id, c.slug, c.name, c.industry, c.schema_name, c.owner_email, "
                        "s.plan_code, s.enabled_modules, s.billing_anchor_day, s.next_billing_at, "
                        "p.name AS plan_name, p.monthly_price_cents, p.max_branches, "
                        "p.commission_rate_bps "
                        "FROM public.companies c "
                        "JOIN public.company_subscriptions s ON s.company_id = c.id "
                        "JOIN public.plans p ON p.code = s.plan_code "
                        "WHERE c.status = 'active' "
                        "AND s.status = 'active' "
                        "AND s.next_billing_at IS NOT NULL "
                        "AND s.next_billing_at <= :ref_time "
                        "ORDER BY s.next_billing_at ASC, c.created_at ASC"
                    ),
                    {"ref_time": ref},
                )
                .mappings()
                .all()
            )
            due_companies = [dict(r) for r in due_rows]

        issued_invoices: list[dict[str, Any]] = []
        for comp in due_companies:
            company_id = UUID(str(comp["id"]))
            company_slug = str(comp["slug"])
            company_name = str(comp["name"])
            owner_email = str(comp["owner_email"])
            period_end = _ensure_utc(comp["next_billing_at"])
            anchor_day = int(comp["billing_anchor_day"] or period_end.day)
            period_start = add_calendar_months(period_end, -1, anchor_day=anchor_day)
            next_billing_after = add_calendar_months(period_end, 1, anchor_day=anchor_day)
            billing_month = period_end.strftime("%Y-%m")
            due_dt = period_end.date()
            plan_fee_cents = int(comp["monthly_price_cents"])
            commission_rate_bps = int(comp["commission_rate_bps"])

            with owner_transaction() as conn:
                mod_rows = (
                    conn.execute(
                        text(
                            "SELECT cms.module_code, mc.name AS module_name, "
                            "cms.effective_price_cents "
                            "FROM public.company_module_subscriptions cms "
                            "JOIN public.module_catalog mc ON mc.code = cms.module_code "
                            "WHERE cms.company_id = :cid AND cms.status = 'active' "
                            "ORDER BY mc.sort_order ASC, cms.module_code ASC"
                        ),
                        {"cid": company_id},
                    )
                    .mappings()
                    .all()
                )
            module_breakdown: list[dict[str, Any]] = [
                {
                    "module_code": str(m["module_code"]),
                    "module_name": str(m["module_name"]),
                    "effective_price_cents": int(m["effective_price_cents"]),
                }
                for m in mod_rows
            ]
            modules_fee_cents = sum(int(m["effective_price_cents"]) for m in module_breakdown)

            ctx = CompanyContext(
                company_id=company_id,
                slug=company_slug,
                name=company_name,
                industry=str(comp["industry"]),
                schema_name=str(comp["schema_name"]),
                plan_code=str(comp["plan_code"]),
                max_branches=int(comp["max_branches"]),
                enabled_modules=frozenset(ModuleKey(m) for m in (comp["enabled_modules"] or [])),
                owner_email=owner_email,
            )
            gross_sales, refunds, net_sales, branch_breakdown = (
                self._aggregate_tenant_commerce_period(
                    ctx, period_start, period_end, commission_rate_bps
                )
            )
            commission_due_cents = calculate_commission_cents(net_sales, commission_rate_bps)
            total_due_cents = plan_fee_cents + modules_fee_cents + commission_due_cents

            with owner_transaction() as conn:
                existing = (
                    conn.execute(
                        text(
                            "SELECT id, invoice_number, status "
                            "FROM public.monthly_commission_invoices "
                            "WHERE company_id = :cid AND billing_month = :bm "
                            "AND invoice_type = 'anniversary'"
                        ),
                        {"cid": company_id, "bm": billing_month},
                    )
                    .mappings()
                    .first()
                )
                already_paid = bool(existing and str(existing["status"]) == "paid")
                if already_paid:
                    assert existing is not None
                    inv_id = UUID(str(existing["id"]))
                elif existing:
                    inv_id = UUID(str(existing["id"]))
                    conn.execute(
                        text(
                            "UPDATE public.monthly_commission_invoices "
                            "SET due_date = :dd, gross_sales_cents = :gross, "
                            "refunds_cents = :ref, net_sales_cents = :net, "
                            "commission_rate_bps = :bps, commission_due_cents = :comm, "
                            "plan_fee_cents = :pfee, modules_fee_cents = :mfee, "
                            "total_due_cents = :tdue, period_start = :ps, period_end = :pe, "
                            "branch_breakdown_json = CAST(:bbrk AS jsonb), "
                            "module_breakdown_json = CAST(:mbrk AS jsonb), "
                            "calculated_by_role = :role "
                            "WHERE id = :id"
                        ),
                        {
                            "dd": due_dt,
                            "gross": gross_sales,
                            "ref": refunds,
                            "net": net_sales,
                            "bps": commission_rate_bps,
                            "comm": commission_due_cents,
                            "pfee": plan_fee_cents,
                            "mfee": modules_fee_cents,
                            "tdue": total_due_cents,
                            "ps": period_start,
                            "pe": period_end,
                            "bbrk": json.dumps(branch_breakdown),
                            "mbrk": json.dumps(module_breakdown),
                            "role": DB_OWNER_ROLE,
                            "id": inv_id,
                        },
                    )
                else:
                    inv_id = uuid4()
                    inv_number = (
                        f"INV-ANV-{company_slug[:6].upper()}-{billing_month.replace('-', '')}"
                    )
                    conn.execute(
                        text(
                            "INSERT INTO public.monthly_commission_invoices "
                            "(id, invoice_number, company_id, billing_month, invoice_type, "
                            "due_date, gross_sales_cents, refunds_cents, net_sales_cents, "
                            "commission_rate_bps, commission_due_cents, plan_fee_cents, "
                            "modules_fee_cents, total_due_cents, period_start, period_end, "
                            "status, branch_breakdown_json, module_breakdown_json, "
                            "calculated_by_role) "
                            "VALUES (:id, :num, :cid, :bm, 'anniversary', :dd, :gross, :ref, :net, "
                            ":bps, :comm, :pfee, :mfee, :tdue, :ps, :pe, 'issued', "
                            "CAST(:bbrk AS jsonb), CAST(:mbrk AS jsonb), :role)"
                        ),
                        {
                            "id": inv_id,
                            "num": inv_number,
                            "cid": company_id,
                            "bm": billing_month,
                            "dd": due_dt,
                            "gross": gross_sales,
                            "ref": refunds,
                            "net": net_sales,
                            "bps": commission_rate_bps,
                            "comm": commission_due_cents,
                            "pfee": plan_fee_cents,
                            "mfee": modules_fee_cents,
                            "tdue": total_due_cents,
                            "ps": period_start,
                            "pe": period_end,
                            "bbrk": json.dumps(branch_breakdown),
                            "mbrk": json.dumps(module_breakdown),
                            "role": DB_OWNER_ROLE,
                        },
                    )

                conn.execute(
                    text(
                        "UPDATE public.company_subscriptions "
                        "SET next_billing_at = :nxt, "
                        "current_period_start = :cps, "
                        "current_period_end = :cpe, "
                        "updated_at = NOW() "
                        "WHERE company_id = :cid"
                    ),
                    {
                        "nxt": next_billing_after,
                        "cps": period_end.date(),
                        "cpe": next_billing_after.date(),
                        "cid": company_id,
                    },
                )

                saved = (
                    conn.execute(
                        text("SELECT * FROM public.monthly_commission_invoices WHERE id = :id"),
                        {"id": inv_id},
                    )
                    .mappings()
                    .one()
                )

            serialized = {
                "id": str(saved["id"]),
                "invoice_number": str(saved["invoice_number"]),
                "company_id": str(saved["company_id"]),
                "company_slug": company_slug,
                "billing_month": str(saved["billing_month"]),
                "invoice_type": str(saved.get("invoice_type") or "anniversary"),
                "due_date": saved["due_date"].isoformat(),
                "gross_sales_cents": int(saved["gross_sales_cents"]),
                "refunds_cents": int(saved["refunds_cents"]),
                "net_sales_cents": int(saved["net_sales_cents"]),
                "commission_rate_bps": int(saved["commission_rate_bps"]),
                "commission_due_cents": int(saved["commission_due_cents"]),
                "plan_fee_cents": int(saved["plan_fee_cents"]),
                "modules_fee_cents": int(saved["modules_fee_cents"]),
                "total_due_cents": int(saved["total_due_cents"]),
                "period_start": (
                    saved["period_start"].isoformat() if saved.get("period_start") else None
                ),
                "period_end": saved["period_end"].isoformat() if saved.get("period_end") else None,
                "status": str(saved["status"]),
                "branch_breakdown": saved["branch_breakdown_json"] or [],
                "module_breakdown": saved["module_breakdown_json"] or [],
                "calculated_by_role": str(saved["calculated_by_role"]),
                "paid_at": saved["paid_at"].isoformat() if saved.get("paid_at") else None,
            }

            if not already_paid:
                _safe_send_email(
                    mail,
                    to_email=owner_email,
                    subject=(
                        f"[Platform Billing] Monthly Statement {serialized['invoice_number']} "
                        f"— Total ${total_due_cents / 100:,.2f}"
                    ),
                    body_text=(
                        f"Company: {company_name} ({company_slug})\n"
                        f"Billing Period: {period_start.date().isoformat()} to "
                        f"{period_end.date().isoformat()}\n"
                        f"Plan ({comp['plan_name']}): ${plan_fee_cents / 100:,.2f}\n"
                        f"Active Add-on Modules: ${modules_fee_cents / 100:,.2f}\n"
                        f"1% Net GMV Commission (${net_sales / 100:,.2f} net): "
                        f"${commission_due_cents / 100:,.2f}\n"
                        f"Total Due: ${total_due_cents / 100:,.2f}\n"
                        f"Next Billing Date: {next_billing_after.date().isoformat()}\n"
                    ),
                )
            issued_invoices.append(serialized)

        return issued_invoices
