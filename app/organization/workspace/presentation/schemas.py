from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from app.shared_kernel.domain.constants import DEFAULT_ACCENT_COLOR, DEFAULT_SURFACE_THEME


class WorkspaceLayoutUpdateRequest(BaseModel):
    brand_name: str = Field(..., min_length=2, max_length=120)
    tagline: str = ""
    accent_color: str = DEFAULT_ACCENT_COLOR
    surface_theme: str = DEFAULT_SURFACE_THEME
    logo_url: str | None = None
    seo_title: str = ""
    seo_description: str = ""
    seo_keywords: str = ""
    header_menu: list[dict[str, Any]] = Field(default_factory=list)
    homepage_blocks: list[dict[str, Any]] = Field(default_factory=list)
    sidebar_items: list[dict[str, Any]] = Field(default_factory=list)
    dashboard_panels: list[dict[str, Any]] = Field(default_factory=list)
    show_storefront_sidebar: bool = True
    storefront_sidebar: list[dict[str, Any]] = Field(default_factory=list)
    home_featured_limit: int = Field(default=4, ge=1, le=24)
    home_blog_limit: int = Field(default=3, ge=1, le=24)
    home_lookup_limit: int = Field(default=3, ge=1, le=24)
    translations: dict[str, dict[str, str]] = Field(default_factory=dict)
    custom_pages: list[dict[str, Any]] = Field(default_factory=list)
    version_lock: int | None = Field(default=None, ge=1)


WorkspaceUiUpdateRequest = WorkspaceLayoutUpdateRequest
