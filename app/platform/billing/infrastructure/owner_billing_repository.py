from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.modules.commerce.public import aggregate_orders_for_billing
from app.organization.branches.public import get_branches_by_ids
from app.platform.billing.domain.rules import (
    calculate_commission_cents,
    compute_anniversary_cycle_window,
    compute_invoice_totals,
    ensure_utc_datetime,
)
from app.platform.billing.infrastructure.models import MonthlyCommissionInvoiceModel
from app.platform.billing.infrastructure.repository import serialize_invoice_model
from app.platform.companies.public import (
    advance_subscription_billing_cycle,
    list_company_module_subscriptions,
    list_due_anniversary_subscriptions,
)
from app.shared_kernel.domain.constants import DB_OWNER_ROLE, ModuleKey
from app.shared_kernel.domain.ports import MailPort
from app.shared_kernel.domain.value_objects import CompanyContext
from app.shared_kernel.infrastructure.db.orm import orm_session
from app.shared_kernel.infrastructure.db.session import (
    owner_advisory_lock,
    owner_company_read_session,
    owner_transaction,
)

logger = logging.getLogger(__name__)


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
            agg = aggregate_orders_for_billing(
                ctx,
                period_start=period_start,
                period_end=period_end,
                conn=conn,
            )
            by_branch: list[dict[str, Any]] = list(agg.get("by_branch") or [])
            branch_ids = [UUID(str(entry["branch_id"])) for entry in by_branch]
            branch_map = get_branches_by_ids(ctx, branch_ids, conn=conn) if branch_ids else {}

        gross_total = int(agg.get("gross_sales_cents") or 0)
        refunds_total = int(agg.get("refunds_cents") or 0)
        net_total = int(agg.get("net_sales_cents") or 0)

        breakdown: list[dict[str, Any]] = []
        for entry in by_branch:
            b_uuid = UUID(str(entry["branch_id"]))
            branch_info = branch_map.get(b_uuid)
            b_name = str(branch_info["name"]) if branch_info is not None else "Branch"
            b_net = max(
                int(entry.get("gross_sales_cents") or 0) - int(entry.get("refunds_cents") or 0),
                0,
            )
            breakdown.append(
                {
                    "branch_id": str(b_uuid),
                    "branch_name": b_name,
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
        ref = ensure_utc_datetime(as_of) if as_of is not None else datetime.now(UTC)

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
            due_companies = list_due_anniversary_subscriptions(ref, conn=conn)

        issued_invoices: list[dict[str, Any]] = []
        for comp in due_companies:
            company_id = UUID(str(comp["id"]))
            company_slug = str(comp["slug"])
            company_name = str(comp["name"])
            owner_email = str(comp["owner_email"])
            cycle = compute_anniversary_cycle_window(
                comp["next_billing_at"],
                int(comp["billing_anchor_day"]) if comp.get("billing_anchor_day") else None,
            )
            period_start = cycle.period_start
            period_end = cycle.period_end
            next_billing_after = cycle.next_billing_at
            billing_month = cycle.billing_month
            due_dt = cycle.due_date
            plan_fee_cents = int(comp["monthly_price_cents"])
            commission_rate_bps = int(comp["commission_rate_bps"])

            with owner_transaction() as conn:
                mod_rows = list_company_module_subscriptions(company_id, status="active", conn=conn)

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
            gross_sales, refunds, _net_sales, branch_breakdown = (
                self._aggregate_tenant_commerce_period(
                    ctx, period_start, period_end, commission_rate_bps
                )
            )
            totals = compute_invoice_totals(
                plan_fee_cents=plan_fee_cents,
                modules_fee_cents=modules_fee_cents,
                gross_sales_cents=gross_sales,
                refunds_cents=refunds,
                commission_rate_bps=commission_rate_bps,
            )
            net_sales = totals.net_sales_cents
            commission_due_cents = totals.commission_due_cents
            total_due_cents = totals.total_due_cents

            with owner_transaction() as conn:
                db = orm_session(conn)
                existing = db.scalar(
                    select(MonthlyCommissionInvoiceModel).where(
                        MonthlyCommissionInvoiceModel.company_id == company_id,
                        MonthlyCommissionInvoiceModel.billing_month == billing_month,
                        MonthlyCommissionInvoiceModel.invoice_type == "anniversary",
                    )
                )
                already_paid = bool(existing is not None and str(existing.status) == "paid")

                if already_paid:
                    assert existing is not None
                    saved_model = existing
                else:
                    inv_number = (
                        f"INV-ANV-{company_slug[:6].upper()}-{billing_month.replace('-', '')}"
                    )
                    upsert_stmt = pg_insert(MonthlyCommissionInvoiceModel).values(
                        id=uuid4(),
                        invoice_number=inv_number,
                        company_id=company_id,
                        billing_month=billing_month,
                        invoice_type="anniversary",
                        due_date=due_dt,
                        gross_sales_cents=gross_sales,
                        refunds_cents=refunds,
                        net_sales_cents=net_sales,
                        commission_rate_bps=commission_rate_bps,
                        commission_due_cents=commission_due_cents,
                        plan_fee_cents=plan_fee_cents,
                        modules_fee_cents=modules_fee_cents,
                        total_due_cents=total_due_cents,
                        period_start=period_start,
                        period_end=period_end,
                        status="issued",
                        branch_breakdown_json=branch_breakdown,
                        module_breakdown_json=module_breakdown,
                        calculated_by_role=DB_OWNER_ROLE,
                    )
                    upserted_model = db.scalar(
                        upsert_stmt.on_conflict_do_update(
                            index_elements=[
                                MonthlyCommissionInvoiceModel.company_id,
                                MonthlyCommissionInvoiceModel.billing_month,
                                MonthlyCommissionInvoiceModel.invoice_type,
                            ],
                            set_={
                                "due_date": upsert_stmt.excluded.due_date,
                                "gross_sales_cents": upsert_stmt.excluded.gross_sales_cents,
                                "refunds_cents": upsert_stmt.excluded.refunds_cents,
                                "net_sales_cents": upsert_stmt.excluded.net_sales_cents,
                                "commission_rate_bps": upsert_stmt.excluded.commission_rate_bps,
                                "commission_due_cents": upsert_stmt.excluded.commission_due_cents,
                                "plan_fee_cents": upsert_stmt.excluded.plan_fee_cents,
                                "modules_fee_cents": upsert_stmt.excluded.modules_fee_cents,
                                "total_due_cents": upsert_stmt.excluded.total_due_cents,
                                "period_start": upsert_stmt.excluded.period_start,
                                "period_end": upsert_stmt.excluded.period_end,
                                "branch_breakdown_json": upsert_stmt.excluded.branch_breakdown_json,
                                "module_breakdown_json": upsert_stmt.excluded.module_breakdown_json,
                                "calculated_by_role": upsert_stmt.excluded.calculated_by_role,
                            },
                            where=(MonthlyCommissionInvoiceModel.status != "paid"),
                        ).returning(MonthlyCommissionInvoiceModel)
                    )
                    if upserted_model is None:
                        already_paid = True
                        saved_model = db.scalars(
                            select(MonthlyCommissionInvoiceModel).where(
                                MonthlyCommissionInvoiceModel.company_id == company_id,
                                MonthlyCommissionInvoiceModel.billing_month == billing_month,
                                MonthlyCommissionInvoiceModel.invoice_type == "anniversary",
                            )
                        ).one()
                    else:
                        saved_model = upserted_model

                advance_subscription_billing_cycle(
                    company_id,
                    next_billing_at=next_billing_after,
                    current_period_start=period_end.date(),
                    current_period_end=next_billing_after.date(),
                    conn=conn,
                )

                serialized = {
                    **serialize_invoice_model(saved_model),
                    "company_slug": company_slug,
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
