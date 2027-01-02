from __future__ import annotations

import html
from contextlib import nullcontext
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import func, insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.platform.billing.domain.rules import (
    calculate_commission_cents,
    calculate_signed_accrual,
    compute_invoice_totals,
    current_billing_month,
    first_day_of_next_month,
    resolve_invoice_total_due_cents,
)
from app.platform.billing.infrastructure.models import (
    CommissionAccrualModel,
    MonthlyCommissionInvoiceModel,
)
from app.platform.companies.public import (
    count_subscriptions_by_plan,
    get_companies_by_ids,
    get_subscription_snapshot,
)
from app.platform.plans.public import get_plans_map
from app.shared_kernel.domain.constants import PLATFORM_COMMISSION_RATE_BPS
from app.shared_kernel.domain.exceptions import NotFoundError, ValidationError
from app.shared_kernel.domain.ports import TransactionHandle
from app.shared_kernel.infrastructure.db.orm import orm_session
from app.shared_kernel.infrastructure.db.session import (
    control_read_session,
    control_session,
    narrow_connection,
)

__all__ = [
    "SqlAlchemyBillingRepository",
    "calculate_commission_cents",
    "current_billing_month",
    "first_day_of_next_month",
    "serialize_invoice_model",
]


def _format_usd(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    return f"{sign}${abs(cents) / 100:,.2f}"


def serialize_invoice_model(inv: MonthlyCommissionInvoiceModel) -> dict[str, Any]:
    plan_fee = int(inv.plan_fee_cents or 0)
    modules_fee = int(inv.modules_fee_cents or 0)
    commission_due = int(inv.commission_due_cents)
    raw_total = int(inv.total_due_cents or 0)
    total_due = resolve_invoice_total_due_cents(
        plan_fee_cents=plan_fee,
        modules_fee_cents=modules_fee,
        commission_due_cents=commission_due,
        stored_total_due_cents=raw_total,
    )
    return {
        "id": str(inv.id),
        "invoice_number": str(inv.invoice_number),
        "company_id": str(inv.company_id),
        "billing_month": str(inv.billing_month),
        "invoice_type": str(inv.invoice_type or "commission"),
        "due_date": inv.due_date.isoformat(),
        "gross_sales_cents": int(inv.gross_sales_cents),
        "refunds_cents": int(inv.refunds_cents),
        "net_sales_cents": int(inv.net_sales_cents),
        "commission_rate_bps": int(inv.commission_rate_bps),
        "commission_due_cents": commission_due,
        "plan_fee_cents": plan_fee,
        "modules_fee_cents": modules_fee,
        "total_due_cents": total_due,
        "period_start": inv.period_start.isoformat() if inv.period_start else None,
        "period_end": inv.period_end.isoformat() if inv.period_end else None,
        "status": str(inv.status),
        "branch_breakdown": list(inv.branch_breakdown_json or []),
        "module_breakdown": list(inv.module_breakdown_json or []),
        "calculated_by_role": str(inv.calculated_by_role or "app_runtime"),
        "paid_at": inv.paid_at.isoformat() if inv.paid_at else None,
    }


class SqlAlchemyBillingRepository:
    def record_commission_accrual(
        self,
        company_id: UUID,
        branch_id: UUID,
        branch_name: str,
        order_id: UUID,
        order_number: str,
        entry_type: str,
        gross_amount_cents: int,
        billing_month: str | None = None,
    ) -> dict[str, Any]:
        month = billing_month or current_billing_month()
        signed_gross, signed_commission = calculate_signed_accrual(
            entry_type, gross_amount_cents, PLATFORM_COMMISSION_RATE_BPS
        )
        accrual_id = uuid4()

        with control_session() as conn:
            orm_session(conn).execute(
                insert(CommissionAccrualModel).values(
                    id=accrual_id,
                    company_id=company_id,
                    branch_id=branch_id,
                    branch_name=branch_name,
                    order_id=order_id,
                    order_number=order_number,
                    billing_month=month,
                    entry_type=entry_type,
                    gross_amount_cents=signed_gross,
                    commission_rate_bps=PLATFORM_COMMISSION_RATE_BPS,
                    commission_cents=signed_commission,
                )
            )
        return {
            "id": str(accrual_id),
            "billing_month": month,
            "entry_type": entry_type,
            "gross_amount_cents": signed_gross,
            "commission_cents": signed_commission,
        }

    def generate_monthly_invoice(
        self, company_id: UUID, company_slug: str, billing_month: str | None = None
    ) -> dict[str, Any]:
        month = billing_month or current_billing_month()
        due_dt = first_day_of_next_month(month)

        with control_session() as conn:
            db = orm_session(conn)
            accruals = db.scalars(
                select(CommissionAccrualModel).where(
                    CommissionAccrualModel.company_id == company_id,
                    CommissionAccrualModel.billing_month == month,
                )
            ).all()

            gross_sales = sum(
                int(a.gross_amount_cents) for a in accruals if str(a.entry_type) == "sale"
            )
            refunds = sum(
                abs(int(a.gross_amount_cents))
                for a in accruals
                if str(a.entry_type) == "refund_reversal"
            )
            accrued_commission = max(sum(int(a.commission_cents) for a in accruals), 0)

            branch_map: dict[str, dict[str, Any]] = {}
            for a in accruals:
                bkey = str(a.branch_id)
                if bkey not in branch_map:
                    branch_map[bkey] = {
                        "branch_id": bkey,
                        "branch_name": str(a.branch_name) or "Branch",
                        "net_sales_cents": 0,
                        "commission_cents": 0,
                    }
                branch_map[bkey]["net_sales_cents"] += int(a.gross_amount_cents)
                branch_map[bkey]["commission_cents"] += int(a.commission_cents)
            breakdown = list(branch_map.values())

            plan_fee_cents = 0
            module_breakdown: list[dict[str, Any]] = []
            try:
                snapshot = get_subscription_snapshot(company_id, conn=conn)
                plan_fee_cents = int(snapshot.get("monthly_price_cents") or 0)
                module_breakdown = [
                    {
                        "module_code": str(m["module_code"]),
                        "module_name": str(m["module_name"]),
                        "effective_price_cents": int(m["effective_price_cents"]),
                    }
                    for m in (snapshot.get("active_modules") or [])
                ]
            except NotFoundError:
                plan_fee_cents = 0
                module_breakdown = []

            modules_fee_cents = sum(int(m["effective_price_cents"]) for m in module_breakdown)
            totals = compute_invoice_totals(
                plan_fee_cents=plan_fee_cents,
                modules_fee_cents=modules_fee_cents,
                gross_sales_cents=gross_sales,
                refunds_cents=refunds,
                commission_rate_bps=PLATFORM_COMMISSION_RATE_BPS,
                commission_due_override_cents=accrued_commission,
            )
            net_sales = totals.net_sales_cents
            commission_due = totals.commission_due_cents
            total_due_cents = totals.total_due_cents

            existing = db.scalar(
                select(MonthlyCommissionInvoiceModel).where(
                    MonthlyCommissionInvoiceModel.company_id == company_id,
                    MonthlyCommissionInvoiceModel.billing_month == month,
                    MonthlyCommissionInvoiceModel.invoice_type == "commission",
                )
            )
            if existing is not None and str(existing.status) == "paid":
                raise ValidationError(
                    f"Invoice {existing.invoice_number} for {month} is already paid"
                )

            inv_number = f"INV-1PCT-{company_slug[:6].upper()}-{month.replace('-', '')}"
            upsert_stmt = pg_insert(MonthlyCommissionInvoiceModel).values(
                id=uuid4(),
                invoice_number=inv_number,
                company_id=company_id,
                billing_month=month,
                invoice_type="commission",
                due_date=due_dt,
                gross_sales_cents=gross_sales,
                refunds_cents=refunds,
                net_sales_cents=net_sales,
                commission_rate_bps=PLATFORM_COMMISSION_RATE_BPS,
                commission_due_cents=commission_due,
                plan_fee_cents=plan_fee_cents,
                modules_fee_cents=modules_fee_cents,
                total_due_cents=total_due_cents,
                status="issued",
                branch_breakdown_json=breakdown,
                module_breakdown_json=module_breakdown,
            )
            inv_id = db.scalar(
                upsert_stmt.on_conflict_do_update(
                    index_elements=[
                        MonthlyCommissionInvoiceModel.company_id,
                        MonthlyCommissionInvoiceModel.billing_month,
                        MonthlyCommissionInvoiceModel.invoice_type,
                    ],
                    set_={
                        "gross_sales_cents": upsert_stmt.excluded.gross_sales_cents,
                        "refunds_cents": upsert_stmt.excluded.refunds_cents,
                        "net_sales_cents": upsert_stmt.excluded.net_sales_cents,
                        "commission_due_cents": upsert_stmt.excluded.commission_due_cents,
                        "plan_fee_cents": upsert_stmt.excluded.plan_fee_cents,
                        "modules_fee_cents": upsert_stmt.excluded.modules_fee_cents,
                        "total_due_cents": upsert_stmt.excluded.total_due_cents,
                        "branch_breakdown_json": upsert_stmt.excluded.branch_breakdown_json,
                        "module_breakdown_json": upsert_stmt.excluded.module_breakdown_json,
                        "due_date": upsert_stmt.excluded.due_date,
                    },
                    where=(MonthlyCommissionInvoiceModel.status != "paid"),
                ).returning(MonthlyCommissionInvoiceModel.id)
            )
            if inv_id is None:
                paid_row = db.scalar(
                    select(MonthlyCommissionInvoiceModel).where(
                        MonthlyCommissionInvoiceModel.company_id == company_id,
                        MonthlyCommissionInvoiceModel.billing_month == month,
                        MonthlyCommissionInvoiceModel.invoice_type == "commission",
                    )
                )
                paid_num = paid_row.invoice_number if paid_row is not None else inv_number
                raise ValidationError(f"Invoice {paid_num} for {month} is already paid")

            db.execute(
                update(CommissionAccrualModel)
                .where(
                    CommissionAccrualModel.company_id == company_id,
                    CommissionAccrualModel.billing_month == month,
                )
                .values(invoice_id=inv_id)
            )
            return self.get_invoice(inv_id, conn=conn)

    def get_invoice(
        self, invoice_id: UUID, *, conn: TransactionHandle | None = None
    ) -> dict[str, Any]:
        sa_conn = narrow_connection(conn)
        cm = nullcontext(sa_conn) if sa_conn is not None else control_read_session()
        with cm as active_conn:
            inv = orm_session(active_conn).scalar(
                select(MonthlyCommissionInvoiceModel).where(
                    MonthlyCommissionInvoiceModel.id == invoice_id
                )
            )
            if inv is None:
                raise NotFoundError("Monthly commission invoice not found")
            return serialize_invoice_model(inv)

    def list_company_invoices(self, company_id: UUID) -> list[dict[str, Any]]:
        with control_read_session() as conn:
            invoices = (
                orm_session(conn)
                .scalars(
                    select(MonthlyCommissionInvoiceModel)
                    .where(MonthlyCommissionInvoiceModel.company_id == company_id)
                    .order_by(
                        MonthlyCommissionInvoiceModel.billing_month.desc(),
                        MonthlyCommissionInvoiceModel.created_at.desc(),
                    )
                )
                .all()
            )
            return [serialize_invoice_model(i) for i in invoices]

    def list_all_invoices(self, *, limit: int = 50) -> list[dict[str, Any]]:
        with control_read_session() as conn:
            invoices = (
                orm_session(conn)
                .scalars(
                    select(MonthlyCommissionInvoiceModel)
                    .order_by(MonthlyCommissionInvoiceModel.created_at.desc())
                    .limit(limit)
                )
                .all()
            )
            company_ids = [i.company_id for i in invoices]
            company_map = get_companies_by_ids(company_ids, conn=conn) if company_ids else {}
            return [
                {
                    **serialize_invoice_model(i),
                    "company_name": str(company_map.get(i.company_id, {}).get("name", "")),
                    "company_slug": str(company_map.get(i.company_id, {}).get("slug", "")),
                }
                for i in invoices
            ]

    def list_company_billing(self, company_id: UUID) -> dict[str, Any]:
        month = current_billing_month()
        with control_read_session() as conn:
            db = orm_session(conn)
            invoices = db.scalars(
                select(MonthlyCommissionInvoiceModel)
                .where(MonthlyCommissionInvoiceModel.company_id == company_id)
                .order_by(
                    MonthlyCommissionInvoiceModel.billing_month.desc(),
                    MonthlyCommissionInvoiceModel.created_at.desc(),
                )
            ).all()
            accruals = db.scalars(
                select(CommissionAccrualModel)
                .where(CommissionAccrualModel.company_id == company_id)
                .order_by(CommissionAccrualModel.created_at.desc())
                .limit(30)
            ).all()

            current_month_net = sum(
                int(a.gross_amount_cents) for a in accruals if str(a.billing_month) == month
            )
            current_month_fee = max(
                sum(int(a.commission_cents) for a in accruals if str(a.billing_month) == month), 0
            )
            return {
                "current_billing_month": month,
                "next_settlement_date": first_day_of_next_month(month).isoformat(),
                "commission_rate_bps": PLATFORM_COMMISSION_RATE_BPS,
                "current_month_net_sales_cents": current_month_net,
                "current_month_estimated_fee_cents": current_month_fee,
                "invoices": [serialize_invoice_model(i) for i in invoices],
                "recent_accruals": [
                    {
                        "id": str(a.id),
                        "branch_name": str(a.branch_name),
                        "order_number": str(a.order_number),
                        "billing_month": str(a.billing_month),
                        "entry_type": str(a.entry_type),
                        "gross_amount_cents": int(a.gross_amount_cents),
                        "commission_cents": int(a.commission_cents),
                        "invoice_id": str(a.invoice_id) if a.invoice_id else None,
                        "created_at": a.created_at.isoformat(),
                    }
                    for a in accruals
                ],
            }

    def mark_invoice_paid(self, invoice_id: UUID, idempotency_key: str) -> dict[str, Any]:
        with control_session() as conn:
            orm_session(conn).execute(
                update(MonthlyCommissionInvoiceModel)
                .where(MonthlyCommissionInvoiceModel.id == invoice_id)
                .values(
                    status="paid",
                    paid_at=func.now(),
                    payment_idempotency_key=idempotency_key,
                )
            )
            return self.get_invoice(invoice_id, conn=conn)

    def mark_overdue_invoices(self, as_of_date: date | None = None) -> list[dict[str, Any]]:
        cutoff = as_of_date or datetime.now(UTC).date()
        with control_session() as conn:
            rows = (
                orm_session(conn)
                .scalars(
                    update(MonthlyCommissionInvoiceModel)
                    .where(
                        MonthlyCommissionInvoiceModel.status == "issued",
                        MonthlyCommissionInvoiceModel.due_date < cutoff,
                    )
                    .values(status="overdue")
                    .returning(MonthlyCommissionInvoiceModel)
                )
                .all()
            )
            return [serialize_invoice_model(r) for r in rows]

    def render_printable_invoice_html(
        self, invoice: dict[str, Any], company_name: str, company_slug: str
    ) -> str:
        safe_company_name = html.escape(str(company_name), quote=True)
        safe_company_slug = html.escape(str(company_slug), quote=True)
        safe_invoice_number = html.escape(str(invoice["invoice_number"]), quote=True)
        safe_billing_month = html.escape(str(invoice["billing_month"]), quote=True)
        safe_due_date = html.escape(str(invoice["due_date"]), quote=True)
        raw_status = str(invoice["status"])
        safe_status_upper = html.escape(raw_status.upper(), quote=True)
        paid_at_val = invoice.get("paid_at")
        safe_paid_at = html.escape(str(paid_at_val), quote=True) if paid_at_val else None

        status_lower = raw_status.lower()
        if status_lower == "paid":
            badge_class = "badge-paid"
        elif status_lower == "overdue":
            badge_class = "badge-overdue"
        else:
            badge_class = "badge-issued"

        gross_cents = int(invoice["gross_sales_cents"])
        refunds_cents = int(invoice["refunds_cents"])
        net_cents = int(invoice["net_sales_cents"])
        rate_bps = int(invoice.get("commission_rate_bps", PLATFORM_COMMISSION_RATE_BPS))
        rate_pct = rate_bps / 100
        commission_due_cents = int(invoice["commission_due_cents"])
        plan_fee_cents = int(invoice.get("plan_fee_cents", 0))
        modules_fee_cents = int(invoice.get("modules_fee_cents", 0))
        total_due_cents = int(
            invoice.get("total_due_cents")
            or (plan_fee_cents + modules_fee_cents + commission_due_cents)
        )

        breakdown = invoice.get("branch_breakdown") or []
        branch_rows_html: list[str] = []
        for entry in breakdown:
            b_name = html.escape(str(entry.get("branch_name") or "Branch"), quote=True)
            b_net = _format_usd(int(entry.get("net_sales_cents", 0)))
            b_comm = _format_usd(int(entry.get("commission_cents", 0)))
            branch_rows_html.append(
                "<tr>"
                f"<td>{b_name}</td>"
                f'<td class="num">{b_net}</td>'
                f'<td class="num">{b_comm}</td>'
                "</tr>"
            )
        if not branch_rows_html:
            branch_rows_html.append(
                '<tr><td colspan="3" class="muted">'
                "No branch sales activity recorded for this billing period."
                "</td></tr>"
            )
        branch_table_body = "\n".join(branch_rows_html)
        paid_meta_html = (
            f"<div><strong>Paid At:</strong> {safe_paid_at}</div>" if safe_paid_at else ""
        )

        module_breakdown = invoice.get("module_breakdown") or []
        subscription_rows_html: list[str] = []
        if plan_fee_cents > 0 or modules_fee_cents > 0:
            subscription_rows_html.append(
                "<tr>"
                "<td>Base Plan Subscription Fee</td>"
                f'<td class="num">{_format_usd(plan_fee_cents)}</td>'
                "</tr>"
            )
            if module_breakdown:
                for mod in module_breakdown:
                    m_name = html.escape(
                        str(mod.get("module_name") or mod.get("module_code") or "Module"),
                        quote=True,
                    )
                    m_code = html.escape(str(mod.get("module_code") or ""), quote=True)
                    m_price = int(mod.get("effective_price_cents", 0))
                    label = (
                        f"Module Add-On: {m_name} (<code>{m_code}</code>)"
                        if m_code
                        else f"Module Add-On: {m_name}"
                    )
                    subscription_rows_html.append(
                        f'<tr><td>{label}</td><td class="num">{_format_usd(m_price)}</td></tr>'
                    )
            elif modules_fee_cents > 0:
                subscription_rows_html.append(
                    "<tr>"
                    "<td>Active Add-on Modules Fee</td>"
                    f'<td class="num">{_format_usd(modules_fee_cents)}</td>'
                    "</tr>"
                )
        subscription_rows_block = "\n        ".join(subscription_rows_html)

        return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Invoice {safe_invoice_number} — {safe_company_name}</title>
  <style>
    @page {{
      size: A4;
      margin: 18mm;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Arial, sans-serif;
      color: #0f172a;
      background: #f8fafc;
      margin: 0;
      padding: 24px;
      line-height: 1.5;
    }}
    .sheet {{
      max-width: 210mm;
      margin: 0 auto;
      background: #ffffff;
      border: 1px solid #e2e8f0;
      border-radius: 8px;
      padding: 36px 40px;
      box-shadow: 0 4px 16px rgba(15, 23, 42, 0.06);
    }}
    .header {{
      display: flex;
      justify-content: space-between;
      align-items: flex-start;
      border-bottom: 2px solid #0f172a;
      padding-bottom: 20px;
      margin-bottom: 24px;
    }}
    .brand h1 {{
      margin: 0 0 4px 0;
      font-size: 22px;
      letter-spacing: -0.02em;
    }}
    .brand p {{
      margin: 0;
      color: #475569;
      font-size: 13px;
    }}
    .invoice-meta {{
      text-align: right;
      font-size: 13px;
    }}
    .invoice-number {{
      font-size: 18px;
      font-weight: 700;
      margin-bottom: 6px;
    }}
    .badge {{
      display: inline-block;
      padding: 4px 10px;
      border-radius: 999px;
      font-size: 12px;
      font-weight: 700;
      letter-spacing: 0.04em;
      margin-top: 6px;
    }}
    .badge-paid {{ background: #dcfce7; color: #166534; border: 1px solid #86efac; }}
    .badge-issued {{ background: #dbeafe; color: #1e40af; border: 1px solid #93c5fd; }}
    .badge-overdue {{ background: #fee2e2; color: #991b1b; border: 1px solid #fca5a5; }}
    .parties {{
      display: flex;
      justify-content: space-between;
      gap: 24px;
      margin-bottom: 28px;
      font-size: 14px;
    }}
    .party h2 {{
      margin: 0 0 6px 0;
      font-size: 11px;
      text-transform: uppercase;
      letter-spacing: 0.06em;
      color: #64748b;
    }}
    table {{
      width: 100%;
      border-collapse: collapse;
      margin-bottom: 24px;
      font-size: 14px;
    }}
    th, td {{
      padding: 10px 12px;
      border-bottom: 1px solid #e2e8f0;
      text-align: left;
    }}
    th {{
      background: #f8fafc;
      font-size: 12px;
      text-transform: uppercase;
      letter-spacing: 0.04em;
      color: #475569;
    }}
    .num {{ text-align: right; font-variant-numeric: tabular-nums; }}
    .total-row td {{
      font-weight: 700;
      font-size: 15px;
      border-top: 2px solid #0f172a;
      border-bottom: 2px solid #0f172a;
      background: #f8fafc;
    }}
    .section-title {{
      font-size: 13px;
      text-transform: uppercase;
      letter-spacing: 0.05em;
      color: #475569;
      margin: 24px 0 8px 0;
    }}
    .muted {{ color: #64748b; font-style: italic; }}
    .footer {{
      margin-top: 28px;
      padding-top: 16px;
      border-top: 1px solid #e2e8f0;
      font-size: 12px;
      color: #64748b;
      display: flex;
      justify-content: space-between;
    }}
    @media print {{
      body {{
        background: #ffffff;
        padding: 0;
      }}
      .sheet {{
        max-width: none;
        border: none;
        border-radius: 0;
        box-shadow: none;
        padding: 0;
      }}
    }}
  </style>
</head>
<body>
  <main class="sheet">
    <header class="header">
      <div class="brand">
        <h1>Platform Billing Statement</h1>
        <p>Monthly {rate_pct:.2f}% GMV Commission Invoice</p>
      </div>
      <div class="invoice-meta">
        <div class="invoice-number">{safe_invoice_number}</div>
        <div><strong>Billing Month:</strong> {safe_billing_month}</div>
        <div><strong>Due Date:</strong> {safe_due_date}</div>
        {paid_meta_html}
        <span class="badge {badge_class}">{safe_status_upper}</span>
      </div>
    </header>

    <section class="parties">
      <div class="party">
        <h2>Billed To</h2>
        <div><strong>{safe_company_name}</strong></div>
        <div>Company Slug: <code>{safe_company_slug}</code></div>
      </div>
      <div class="party" style="text-align: right;">
        <h2>Issuer</h2>
        <div><strong>Modular SaaS Platform</strong></div>
        <div>1% Net GMV Settlement Program</div>
      </div>
    </section>

    <h3 class="section-title">Commission Summary</h3>
    <table>
      <thead>
        <tr>
          <th>Description</th>
          <th class="num">Amount (USD)</th>
        </tr>
      </thead>
      <tbody>
        <tr>
          <td>Gross Sales ({safe_billing_month})</td>
          <td class="num">{_format_usd(gross_cents)}</td>
        </tr>
        <tr>
          <td>Less: Refunds &amp; Reversals</td>
          <td class="num">-{_format_usd(refunds_cents)}</td>
        </tr>
        <tr>
          <td><strong>Net Commissionable Sales</strong></td>
          <td class="num"><strong>{_format_usd(net_cents)}</strong></td>
        </tr>
        {subscription_rows_block}
        <tr>
          <td>Platform Commission Due ({rate_pct:.2f}% / {rate_bps} bps)</td>
          <td class="num">{_format_usd(commission_due_cents)}</td>
        </tr>
        <tr class="total-row">
          <td>Total Statement Due</td>
          <td class="num">{_format_usd(total_due_cents)}</td>
        </tr>
      </tbody>
    </table>

    <h3 class="section-title">Branch Breakdown</h3>
    <table>
      <thead>
        <tr>
          <th>Branch</th>
          <th class="num">Net Sales (USD)</th>
          <th class="num">Commission (USD)</th>
        </tr>
      </thead>
      <tbody>
        {branch_table_body}
      </tbody>
    </table>

    <footer class="footer">
      <span>Invoice {safe_invoice_number}</span>
      <span>Settlement due on the 1st of the following month ({safe_due_date})</span>
    </footer>
  </main>
</body>
</html>"""

    def platform_revenue_summary(self) -> dict[str, Any]:
        with control_read_session() as conn:
            db = orm_session(conn)
            plan_counts = count_subscriptions_by_plan(active_only=True, conn=conn)
            plans_map = get_plans_map(conn=conn)
            sub_mrr = sum(
                int(cnt) * int(plans_map[code]["monthly_price_cents"])
                for code, cnt in plan_counts.items()
                if code in plans_map
            )
            comm_collected = int(
                db.scalar(
                    select(
                        func.coalesce(
                            func.sum(MonthlyCommissionInvoiceModel.commission_due_cents), 0
                        )
                    ).where(MonthlyCommissionInvoiceModel.status == "paid")
                )
                or 0
            )
            comm_outstanding = int(
                db.scalar(
                    select(
                        func.coalesce(
                            func.sum(MonthlyCommissionInvoiceModel.commission_due_cents), 0
                        )
                    ).where(MonthlyCommissionInvoiceModel.status.in_(("issued", "overdue")))
                )
                or 0
            )
            invoices = db.scalars(
                select(MonthlyCommissionInvoiceModel)
                .order_by(MonthlyCommissionInvoiceModel.created_at.desc())
                .limit(20)
            ).all()
            company_ids = [i.company_id for i in invoices]
            company_map = get_companies_by_ids(company_ids, conn=conn) if company_ids else {}

            return {
                "subscription_mrr_cents": sub_mrr,
                "commission_collected_cents": comm_collected,
                "commission_outstanding_cents": comm_outstanding,
                "invoices": [
                    {
                        **serialize_invoice_model(i),
                        "company_name": str(company_map.get(i.company_id, {}).get("name", "")),
                        "company_slug": str(company_map.get(i.company_id, {}).get("slug", "")),
                    }
                    for i in invoices
                ],
            }
