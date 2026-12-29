from __future__ import annotations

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

            existing = (
                conn.execute(
                    text(
                        "SELECT id, invoice_number, status FROM public.monthly_commission_invoices "
                        "WHERE company_id = :cid AND billing_month = :bm"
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
                        "branch_breakdown_json = CAST(:brk AS jsonb), due_date = :dd "
                        "WHERE id = :id"
                    ),
                    {
                        "gross": gross_sales,
                        "ref": refunds,
                        "net": net_sales,
                        "due": commission_due,
                        "brk": json.dumps(breakdown),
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
                        "(id, invoice_number, company_id, billing_month, due_date, "
                        "gross_sales_cents, refunds_cents, net_sales_cents, commission_rate_bps, "
                        "commission_due_cents, status, branch_breakdown_json) "
                        "VALUES (:id, :num, :cid, :bm, :dd, :gross, :ref, :net, :bps, :due, "
                        "'issued', CAST(:brk AS jsonb))"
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
                        "brk": json.dumps(breakdown),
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
                        "WHERE company_id = :cid ORDER BY billing_month DESC"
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
                        "FROM public.monthly_commission_invoices WHERE status = 'issued'"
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
        return {
            "id": str(row["id"]),
            "invoice_number": str(row["invoice_number"]),
            "company_id": str(row["company_id"]),
            "billing_month": str(row["billing_month"]),
            "due_date": row["due_date"].isoformat(),
            "gross_sales_cents": int(row["gross_sales_cents"]),
            "refunds_cents": int(row["refunds_cents"]),
            "net_sales_cents": int(row["net_sales_cents"]),
            "commission_rate_bps": int(row["commission_rate_bps"]),
            "commission_due_cents": int(row["commission_due_cents"]),
            "status": str(row["status"]),
            "branch_breakdown": row["branch_breakdown_json"],
            "paid_at": row["paid_at"].isoformat() if row.get("paid_at") else None,
        }
