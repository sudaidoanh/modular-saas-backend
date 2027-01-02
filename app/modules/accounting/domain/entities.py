from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from app.shared_kernel.domain.exceptions import ValidationError


@dataclass(frozen=True)
class JournalLineSpec:
    account_code: str
    debit_cents: int
    credit_cents: int
    memo: str = ""

    def __post_init__(self) -> None:
        if not self.account_code or not self.account_code.strip():
            raise ValidationError("Journal line account_code must be non-empty")
        if (
            isinstance(self.debit_cents, bool)
            or not isinstance(self.debit_cents, int)
            or isinstance(self.credit_cents, bool)
            or not isinstance(self.credit_cents, int)
        ):
            raise ValidationError("Journal line debit_cents and credit_cents must be integers")
        if self.debit_cents < 0 or self.credit_cents < 0:
            raise ValidationError("Journal line debit_cents and credit_cents must be >= 0")


@dataclass(frozen=True)
class BalancedJournalDraft:
    description: str
    lines: tuple[JournalLineSpec, ...]
    entry_date: date | None = None

    def __post_init__(self) -> None:
        if len(self.lines) < 2:
            raise ValidationError("Journal entry must contain at least 2 lines")
        if not any(ln.debit_cents > 0 or ln.credit_cents > 0 for ln in self.lines):
            raise ValidationError("Journal entry must have at least one non-zero line")
        total_debit = self.total_debit_cents
        total_credit = self.total_credit_cents
        if total_debit <= 0 or total_debit != total_credit:
            raise ValidationError(
                f"Unbalanced journal entry: debit={total_debit} != credit={total_credit}"
            )

    @property
    def total_debit_cents(self) -> int:
        return sum(ln.debit_cents for ln in self.lines)

    @property
    def total_credit_cents(self) -> int:
        return sum(ln.credit_cents for ln in self.lines)

    @classmethod
    def from_tuples(
        cls,
        *,
        description: str,
        lines: Sequence[tuple[str, int, int, str]],
        entry_date: date | None = None,
    ) -> BalancedJournalDraft:
        specs = tuple(
            JournalLineSpec(
                account_code=acc_code,
                debit_cents=dr,
                credit_cents=cr,
                memo=memo,
            )
            for acc_code, dr, cr, memo in lines
        )
        return cls(description=description, lines=specs, entry_date=entry_date)

    def to_tuples(self) -> list[tuple[str, int, int, str]]:
        return [(ln.account_code, ln.debit_cents, ln.credit_cents, ln.memo) for ln in self.lines]
