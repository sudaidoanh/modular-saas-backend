from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import Boolean, DateTime, Integer, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.shared_kernel.infrastructure.db.orm import TenantBase


class WorkspaceUiConfigModel(TenantBase):
    __tablename__ = "workspace_ui_configs"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    company_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False, unique=True)
    brand_name: Mapped[str] = mapped_column(String(120), nullable=False)
    tagline: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    accent_color: Mapped[str] = mapped_column(String(24), nullable=False, default="#0F766E")
    surface_theme: Mapped[str] = mapped_column(String(24), nullable=False, default="light")
    logo_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    seo_title: Mapped[str] = mapped_column(String(160), nullable=False, default="")
    seo_description: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    seo_keywords: Mapped[str] = mapped_column(String(240), nullable=False, default="")
    header_menu_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list
    )
    homepage_blocks_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list
    )
    sidebar_items_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list
    )
    dashboard_panels_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list
    )
    show_storefront_sidebar: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    storefront_sidebar_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list
    )
    home_featured_limit: Mapped[int] = mapped_column(Integer, nullable=False, default=4)
    home_blog_limit: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    home_lookup_limit: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    translations_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    custom_pages_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list
    )
    version_lock: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
