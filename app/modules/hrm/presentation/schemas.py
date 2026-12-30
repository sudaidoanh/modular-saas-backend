from __future__ import annotations

from pydantic import BaseModel, Field


class EmployeeCreateRequest(BaseModel):
    branch_id: str | None = None
    employee_code: str = Field(..., min_length=2, max_length=32)
    full_name: str = Field(..., min_length=2, max_length=120)
    email: str = Field(..., min_length=4, max_length=160)
    department: str = Field(..., min_length=2, max_length=64)
    job_title: str = Field(..., min_length=2, max_length=80)
    monthly_salary_cents: int = Field(..., ge=0)


class EmployeeUpdateRequest(BaseModel):
    branch_id: str | None = None
    full_name: str | None = Field(default=None, min_length=2, max_length=120)
    email: str | None = None
    department: str | None = None
    job_title: str | None = None
    monthly_salary_cents: int | None = Field(default=None, ge=0)
    status: str | None = None
    version_lock: int | None = Field(default=None, ge=1)


class PayrollRunRequest(BaseModel):
    pay_month: str = Field(..., pattern=r"^\d{4}-(0[1-9]|1[0-2])$")
    branch_id: str | None = None
