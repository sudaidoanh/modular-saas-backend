from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field

from app.shared_kernel.domain.constants import PlanCode


class ProvisionCompanyRequest(BaseModel):
    slug: str = Field(
        ..., min_length=3, max_length=40, pattern=r"^[a-z0-9][a-z0-9-]{1,38}[a-z0-9]$"
    )
    name: str = Field(..., min_length=2, max_length=120)
    industry: str = Field(..., min_length=2, max_length=64)
    owner_email: str = Field(..., min_length=4, max_length=160)
    plan_code: str = PlanCode.GROWTH.value


class MonthlyCloseRequest(BaseModel):
    billing_month: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}$")


class MarkOverdueRequest(BaseModel):
    as_of_date: date | None = None


class CompanyStatusUpdateRequest(BaseModel):
    status: Literal["active", "suspended"]
    version_lock: int | None = Field(default=None, ge=1)


class PlanUpdateRequest(BaseModel):
    monthly_price_cents: int | None = Field(default=None, ge=0)
    max_branches: int | None = Field(default=None, ge=1)
    module_discount_pct: int | None = Field(default=None, ge=0, le=90)
    description: str | None = None
    version_lock: int | None = Field(default=None, ge=1)


class UnifiedPaymentSimulateRequest(BaseModel):
    flow_type: str = Field(..., pattern=r"^(order|commission_invoice|subscription|lookup)$")
    reference_id: str
    intent_id: str
    event_type: str = Field(..., pattern=r"^payment\.(succeeded|failed|refunded)$")
    idempotency_key: str = Field(..., min_length=4, max_length=128)
    plan_code: str | None = None
