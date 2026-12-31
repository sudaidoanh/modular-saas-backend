from __future__ import annotations

from datetime import date, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import BigInteger, Date, DateTime, Integer, String, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.shared_kernel.infrastructure.db.orm import ControlBase


class MonthlyCommissionInvoiceModel(ControlBase):
    __tablename__ = "monthly_commission_invoices"
    __table_args__ = (
        UniqueConstraint(
            "company_id",
            "billing_month",
            "invoice_type",
            name="monthly_commission_invoices_company_month_type_key",
        ),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    invoice_number: Mapped[str] = mapped_column(String(48), nullable=False, unique=True)
    company_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    billing_month: Mapped[str] = mapped_column(String(7), nullable=False)
    invoice_type: Mapped[str] = mapped_column(String(24), nullable=False, default="commission")
    due_date: Mapped[date] = mapped_column(Date, nullable=False)
    gross_sales_cents: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    refunds_cents: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    net_sales_cents: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    commission_rate_bps: Mapped[int] = mapped_column(Integer, nullable=False, default=100)
    commission_due_cents: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    plan_fee_cents: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    modules_fee_cents: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    total_due_cents: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    period_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    period_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    module_breakdown_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list
    )
    calculated_by_role: Mapped[str] = mapped_column(
        String(40), nullable=False, default="app_runtime"
    )
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="issued")
    branch_breakdown_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list
    )
    payment_idempotency_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class CommissionAccrualModel(ControlBase):
    __tablename__ = "commission_accruals"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    company_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    branch_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    branch_name: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    order_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    order_number: Mapped[str] = mapped_column(String(48), nullable=False)
    billing_month: Mapped[str] = mapped_column(String(7), nullable=False)
    entry_type: Mapped[str] = mapped_column(String(24), nullable=False)
    gross_amount_cents: Mapped[int] = mapped_column(BigInteger, nullable=False)
    commission_rate_bps: Mapped[int] = mapped_column(Integer, nullable=False, default=100)
    commission_cents: Mapped[int] = mapped_column(BigInteger, nullable=False)
    invoice_id: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
