from __future__ import annotations

import html
import json
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import text

from app.shared_kernel.domain.constants import PLATFORM_COMMISSION_RATE_BPS
from app.shared_kernel.domain.exceptions import NotFoundError, ValidationError
from app.shared_kernel.infrastructure.db.session import control_session


def current_billing_month() -> str:
    return datetime.now(UTC).strftime("%Y-%m")


def first_day_of_next_month(billing_month: str) -> date:
    """Due date for monthly 1% GMV commission is always the 1st of the following month."""
    year_s, month_s = billing_month.split("-")
    year, month = int(year_s), int(month_s)
    if month == 12:
        return date(year + 1, 1, 1)
    return date(year, month + 1, 1)


def calculate_commission_cents(
    amount_cents: int, rate_bps: int = PLATFORM_COMMISSION_RATE_BPS
) -> int:
    """Calculate exact 1% (100 bps) platform fee using banker-safe integer rounding."""
    return round(amount_cents * rate_bps / 10_000)


def _format_usd(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    return f"{sign}${abs(cents) / 100:,.2f}"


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
        sign = -1 if entry_type == "refund_reversal" else 1
        signed_gross = sign * abs(gross_amount_cents)
        signed_commission = sign * calculate_commission_cents(abs(gross_amount_cents))
        accrual_id = uuid4()

        with control_session() as conn:
            conn.execute(
                text(
                    "INSERT INTO public.commission_accruals "
                    "(id, company_id, branch_id, branch_name, order_id, order_number, "
                    "billing_month, entry_type, gross_amount_cents, commission_rate_bps, "
                    "commission_cents) "
                    "VALUES (:id, :cid, :bid, :bname, :oid, :onum, :bm, :etype, "
                    ":gross, :bps, :comm)"
                ),
                {
                    "id": accrual_id,
                    "cid": company_id,
                    "bid": branch_id,
                    "bname": branch_name,
                    "oid": order_id,
                    "onum": order_number,
                    "bm": month,
                    "etype": entry_type,
                    "gross": signed_gross,
                    "bps": PLATFORM_COMMISSION_RATE_BPS,
                    "comm": signed_commission,
                },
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
            accruals = (
                conn.execute(
                    text(
                        "SELECT id, branch_id, branch_name, entry_type, gross_amount_cents, "
                        "commission_cents FROM public.commission_accruals "
                        "WHERE company_id = :cid AND billing_month = :bm"
                    ),
                    {"cid": company_id, "bm": month},
                )
                .mappings()
                .all()
            )

            gross_sales = sum(
                int(a["gross_amount_cents"]) for a in accruals if a["entry_type"] == "sale"
            )
            refunds = sum(
                abs(int(a["gross_amount_cents"]))
                for a in accruals
                if a["entry_type"] == "refund_reversal"
            )
            net_sales = max(gross_sales - refunds, 0)
            commission_due = max(sum(int(a["commission_cents"]) for a in accruals), 0)

            branch_map: dict[str, dict[str, Any]] = {}
            for a in accruals:
                bkey = str(a["branch_id"])
                if bkey not in branch_map:
                    branch_map[bkey] = {
                        "branch_id": bkey,
                        "branch_name": str(a["branch_name"]) or "Branch",
                        "net_sales_cents": 0,
                        "commission_cents": 0,
                    }
                branch_map[bkey]["net_sales_cents"] += int(a["gross_amount_cents"])
                branch_map[bkey]["commission_cents"] += int(a["commission_cents"])
            breakdown = list(branch_map.values())

            plan_row = (
                conn.execute(
                    text(
                        "SELECT p.monthly_price_cents "
                        "FROM public.company_subscriptions s "
                        "JOIN public.plans p ON p.code = s.plan_code "
                        "WHERE s.company_id = :cid"
                    ),
                    {"cid": company_id},
                )
                .mappings()
                .first()
            )
            plan_fee_cents = int(plan_row["monthly_price_cents"]) if plan_row else 0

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
            total_due_cents = plan_fee_cents + modules_fee_cents + commission_due

            existing = (
                conn.execute(
                    text(
                        "SELECT id, invoice_number, status FROM public.monthly_commission_invoices "
                        "WHERE company_id = :cid AND billing_month = :bm "
                        "AND invoice_type = 'commission'"
                    ),
                    {"cid": company_id, "bm": month},
                )
                .mappings()
                .first()
            )

            if existing:
                if existing["status"] == "paid":
                    raise ValidationError(
                        f"Invoice {existing['invoice_number']} for {month} is already paid"
                    )
                inv_id = existing["id"]
                inv_number = str(existing["invoice_number"])
                conn.execute(
                    text(
                        "UPDATE public.monthly_commission_invoices "
                        "SET gross_sales_cents = :gross, refunds_cents = :ref, "
                        "net_sales_cents = :net, commission_due_cents = :due, "
                        "plan_fee_cents = :pfee, modules_fee_cents = :mfee, "
                        "total_due_cents = :tdue, "
                        "branch_breakdown_json = CAST(:brk AS jsonb), "
                        "module_breakdown_json = CAST(:mbrk AS jsonb), due_date = :dd "
                        "WHERE id = :id"
                    ),
                    {
                        "gross": gross_sales,
                        "ref": refunds,
                        "net": net_sales,
                        "due": commission_due,
                        "pfee": plan_fee_cents,
                        "mfee": modules_fee_cents,
                        "tdue": total_due_cents,
                        "brk": json.dumps(breakdown),
                        "mbrk": json.dumps(module_breakdown),
                        "dd": due_dt,
                        "id": inv_id,
                    },
                )
            else:
                inv_id = uuid4()
                inv_number = f"INV-1PCT-{company_slug[:6].upper()}-{month.replace('-', '')}"
                conn.execute(
                    text(
                        "INSERT INTO public.monthly_commission_invoices "
                        "(id, invoice_number, company_id, billing_month, invoice_type, due_date, "
                        "gross_sales_cents, refunds_cents, net_sales_cents, commission_rate_bps, "
                        "commission_due_cents, plan_fee_cents, modules_fee_cents, "
                        "total_due_cents, status, branch_breakdown_json, module_breakdown_json) "
                        "VALUES (:id, :num, :cid, :bm, 'commission', :dd, :gross, :ref, :net, "
                        ":bps, :due, :pfee, :mfee, :tdue, 'issued', CAST(:brk AS jsonb), "
                        "CAST(:mbrk AS jsonb))"
                    ),
                    {
                        "id": inv_id,
                        "num": inv_number,
                        "cid": company_id,
                        "bm": month,
                        "dd": due_dt,
                        "gross": gross_sales,
                        "ref": refunds,
                        "net": net_sales,
                        "bps": PLATFORM_COMMISSION_RATE_BPS,
                        "due": commission_due,
                        "pfee": plan_fee_cents,
                        "mfee": modules_fee_cents,
                        "tdue": total_due_cents,
                        "brk": json.dumps(breakdown),
                        "mbrk": json.dumps(module_breakdown),
                    },
                )

            conn.execute(
                text(
                    "UPDATE public.commission_accruals SET invoice_id = :inv_id "
                    "WHERE company_id = :cid AND billing_month = :bm"
                ),
                {"inv_id": inv_id, "cid": company_id, "bm": month},
            )

        return self.get_invoice(inv_id)

    def get_invoice(self, invoice_id: UUID) -> dict[str, Any]:
        with control_session() as conn:
            row = (
                conn.execute(
                    text("SELECT * FROM public.monthly_commission_invoices WHERE id = :id"),
                    {"id": invoice_id},
                )
                .mappings()
                .first()
            )
            if not row:
                raise NotFoundError("Monthly commission invoice not found")
            return self._serialize_invoice(dict(row))

    def list_company_billing(self, company_id: UUID) -> dict[str, Any]:
        month = current_billing_month()
        with control_session() as conn:
            invoices = (
                conn.execute(
                    text(
                        "SELECT * FROM public.monthly_commission_invoices "
                        "WHERE company_id = :cid ORDER BY billing_month DESC, created_at DESC"
                    ),
                    {"cid": company_id},
                )
                .mappings()
                .all()
            )
            accruals = (
                conn.execute(
                    text(
                        "SELECT id, branch_name, order_number, billing_month, entry_type, "
                        "gross_amount_cents, commission_cents, invoice_id, created_at "
                        "FROM public.commission_accruals WHERE company_id = :cid "
                        "ORDER BY created_at DESC LIMIT 30"
                    ),
                    {"cid": company_id},
                )
                .mappings()
                .all()
            )

        current_month_net = sum(
            int(a["gross_amount_cents"]) for a in accruals if a["billing_month"] == month
        )
        current_month_fee = max(
            sum(int(a["commission_cents"]) for a in accruals if a["billing_month"] == month), 0
        )
        return {
            "current_billing_month": month,
            "next_settlement_date": first_day_of_next_month(month).isoformat(),
            "commission_rate_bps": PLATFORM_COMMISSION_RATE_BPS,
            "current_month_net_sales_cents": current_month_net,
            "current_month_estimated_fee_cents": current_month_fee,
            "invoices": [self._serialize_invoice(dict(i)) for i in invoices],
            "recent_accruals": [
                {
                    **dict(a),
                    "id": str(a["id"]),
                    "invoice_id": str(a["invoice_id"]) if a["invoice_id"] else None,
                    "created_at": a["created_at"].isoformat(),
                }
                for a in accruals
            ],
        }

    def mark_invoice_paid(self, invoice_id: UUID, idempotency_key: str) -> dict[str, Any]:
        with control_session() as conn:
            conn.execute(
                text(
                    "UPDATE public.monthly_commission_invoices "
                    "SET status = 'paid', paid_at = NOW(), payment_idempotency_key = :ikey "
                    "WHERE id = :id"
                ),
                {"id": invoice_id, "ikey": idempotency_key},
            )
        return self.get_invoice(invoice_id)

    def mark_overdue_invoices(self, as_of_date: date | None = None) -> list[dict[str, Any]]:
        cutoff = as_of_date or datetime.now(UTC).date()
        with control_session() as conn:
            rows = (
                conn.execute(
                    text(
                        "UPDATE public.monthly_commission_invoices "
                        "SET status = 'overdue' "
                        "WHERE status = 'issued' AND due_date < :cutoff "
                        "RETURNING *"
                    ),
                    {"cutoff": cutoff},
                )
                .mappings()
                .all()
            )
        return [self._serialize_invoice(dict(r)) for r in rows]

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
        with control_session() as conn:
            sub_mrr = int(
                conn.execute(
                    text(
                        "SELECT COALESCE(SUM(p.monthly_price_cents), 0) "
                        "FROM public.company_subscriptions s "
                        "JOIN public.plans p ON p.code = s.plan_code WHERE s.status = 'active'"
                    )
                ).scalar_one()
            )
            comm_collected = int(
                conn.execute(
                    text(
                        "SELECT COALESCE(SUM(commission_due_cents), 0) "
                        "FROM public.monthly_commission_invoices WHERE status = 'paid'"
                    )
                ).scalar_one()
            )
            comm_outstanding = int(
                conn.execute(
                    text(
                        "SELECT COALESCE(SUM(commission_due_cents), 0) "
                        "FROM public.monthly_commission_invoices "
                        "WHERE status IN ('issued', 'overdue')"
                    )
                ).scalar_one()
            )
            invoices = (
                conn.execute(
                    text(
                        "SELECT i.*, c.name AS company_name, c.slug AS company_slug "
                        "FROM public.monthly_commission_invoices i "
                        "JOIN public.companies c ON c.id = i.company_id "
                        "ORDER BY i.created_at DESC LIMIT 20"
                    )
                )
                .mappings()
                .all()
            )
        return {
            "subscription_mrr_cents": sub_mrr,
            "commission_collected_cents": comm_collected,
            "commission_outstanding_cents": comm_outstanding,
            "invoices": [
                {
                    **self._serialize_invoice(dict(i)),
                    "company_name": str(i["company_name"]),
                    "company_slug": str(i["company_slug"]),
                }
                for i in invoices
            ],
        }

    def _serialize_invoice(self, row: dict[str, Any]) -> dict[str, Any]:
        plan_fee = int(row.get("plan_fee_cents") or 0)
        modules_fee = int(row.get("modules_fee_cents") or 0)
        commission_due = int(row["commission_due_cents"])
        raw_total = int(row.get("total_due_cents") or 0)
        total_due = raw_total if raw_total > 0 else (plan_fee + modules_fee + commission_due)
        return {
            "id": str(row["id"]),
            "invoice_number": str(row["invoice_number"]),
            "company_id": str(row["company_id"]),
            "billing_month": str(row["billing_month"]),
            "invoice_type": str(row.get("invoice_type") or "commission"),
            "due_date": row["due_date"].isoformat(),
            "gross_sales_cents": int(row["gross_sales_cents"]),
            "refunds_cents": int(row["refunds_cents"]),
            "net_sales_cents": int(row["net_sales_cents"]),
            "commission_rate_bps": int(row["commission_rate_bps"]),
            "commission_due_cents": commission_due,
            "plan_fee_cents": plan_fee,
            "modules_fee_cents": modules_fee,
            "total_due_cents": total_due,
            "period_start": row["period_start"].isoformat() if row.get("period_start") else None,
            "period_end": row["period_end"].isoformat() if row.get("period_end") else None,
            "status": str(row["status"]),
            "branch_breakdown": row["branch_breakdown_json"],
            "module_breakdown": row.get("module_breakdown_json") or [],
            "calculated_by_role": str(row.get("calculated_by_role") or "app_runtime"),
            "paid_at": row["paid_at"].isoformat() if row.get("paid_at") else None,
        }
