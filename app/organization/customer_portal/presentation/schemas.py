from __future__ import annotations

from pydantic import BaseModel, Field


class CustomerOtpRequest(BaseModel):
    email: str = Field(..., min_length=4, max_length=160)


class CustomerOtpVerifyRequest(BaseModel):
    email: str = Field(..., min_length=4, max_length=160)
    code: str = Field(..., pattern=r"^\d{6}$")
