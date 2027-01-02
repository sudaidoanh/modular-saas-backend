from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from app.shared_kernel.domain.exceptions import ValidationError

PAY_MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


def validate_pay_month(pay_month: str) -> str:
    if not isinstance(pay_month, str) or not PAY_MONTH_RE.fullmatch(pay_month):
        raise ValidationError(f"Invalid pay_month '{pay_month}': expected YYYY-MM")
    return pay_month


def validate_base_salary_cents(
    base_salary_cents: int, *, field_name: str = "monthly_salary_cents"
) -> int:
    if (
        isinstance(base_salary_cents, bool)
        or not isinstance(base_salary_cents, int)
        or base_salary_cents < 0
    ):
        raise ValidationError(f"{field_name} must be an integer >= 0")
    return base_salary_cents


@dataclass(frozen=True)
class PayrollSummary:
    pay_month: str
    employee_count: int
    total_gross_cents: int
    total_deductions_cents: int = 0
    total_net_cents: int | None = None

    def __post_init__(self) -> None:
        validate_pay_month(self.pay_month)
        if (
            isinstance(self.employee_count, bool)
            or not isinstance(self.employee_count, int)
            or self.employee_count < 0
        ):
            raise ValidationError("employee_count must be an integer >= 0")
        if (
            isinstance(self.total_gross_cents, bool)
            or not isinstance(self.total_gross_cents, int)
            or self.total_gross_cents < 0
        ):
            raise ValidationError("total_gross_cents must be an integer >= 0")
        if (
            isinstance(self.total_deductions_cents, bool)
            or not isinstance(self.total_deductions_cents, int)
            or self.total_deductions_cents < 0
        ):
            raise ValidationError("total_deductions_cents must be an integer >= 0")
        computed_net = self.total_gross_cents - self.total_deductions_cents
        if self.total_net_cents is None:
            object.__setattr__(self, "total_net_cents", computed_net)
        elif (
            isinstance(self.total_net_cents, bool)
            or not isinstance(self.total_net_cents, int)
            or self.total_net_cents != computed_net
        ):
            raise ValidationError(
                "total_net_cents must equal total_gross_cents - total_deductions_cents"
            )
        if self.total_net_cents is not None and self.total_net_cents < 0:
            raise ValidationError("total_net_cents must be >= 0")

    @classmethod
    def from_salaries(
        cls,
        *,
        pay_month: str,
        base_salaries_cents: Sequence[int],
        deductions_cents: int = 0,
    ) -> PayrollSummary:
        validated = [
            validate_base_salary_cents(salary, field_name="base_salary_cents")
            for salary in base_salaries_cents
        ]
        if (
            isinstance(deductions_cents, bool)
            or not isinstance(deductions_cents, int)
            or deductions_cents < 0
        ):
            raise ValidationError("total_deductions_cents must be an integer >= 0")
        total_gross = sum(validated)
        total_net = total_gross - deductions_cents
        if total_net < 0:
            raise ValidationError("total_net_cents must be >= 0")
        return cls(
            pay_month=pay_month,
            employee_count=len(validated),
            total_gross_cents=total_gross,
            total_deductions_cents=deductions_cents,
            total_net_cents=total_net,
        )
