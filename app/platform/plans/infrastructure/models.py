from __future__ import annotations

from sqlalchemy import Boolean, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.shared_kernel.infrastructure.db.orm import ControlBase


class PlanModel(ControlBase):
    __tablename__ = "plans"

    code: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    monthly_price_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    commission_rate_bps: Mapped[int] = mapped_column(Integer, nullable=False, default=100)
    max_branches: Mapped[int] = mapped_column(Integer, nullable=False)
    module_discount_pct: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    default_modules: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, default=lambda: ["blog"]
    )
    included_modules: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    version_lock: Mapped[int] = mapped_column(Integer, nullable=False, default=1)


class ModuleCatalogModel(ControlBase):
    __tablename__ = "module_catalog"

    code: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    base_monthly_price_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    depends_on: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    is_default_free: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
