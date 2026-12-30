from __future__ import annotations

from datetime import date

from pydantic import BaseModel, Field


class ManualJournalLine(BaseModel):
    account_code: str
    debit_cents: int = Field(default=0, ge=0)
    credit_cents: int = Field(default=0, ge=0)
    memo: str = ""


class ManualJournalRequest(BaseModel):
    branch_id: str | None = None
    description: str = Field(..., min_length=3, max_length=240)
    entry_date: date | None = None
    lines: list[ManualJournalLine] = Field(..., min_length=2)


class PeriodLockCreateRequest(BaseModel):
    period_month: str = Field(..., pattern=r"^\d{4}-(0[1-9]|1[0-2])$")
