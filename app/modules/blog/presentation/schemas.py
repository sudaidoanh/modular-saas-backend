from __future__ import annotations

from pydantic import BaseModel, Field


class BlogPostCreateRequest(BaseModel):
    slug: str = Field(..., min_length=3, max_length=120)
    title: str = Field(..., min_length=3, max_length=180)
    excerpt: str = ""
    content_md: str = ""
    cover_image_url: str | None = None
    seo_title: str = ""
    seo_description: str = ""
    author_name: str = ""
    is_published: bool = True
    translations: dict[str, dict[str, str]] = Field(default_factory=dict)


class BlogPostUpdateRequest(BaseModel):
    title: str | None = Field(default=None, min_length=3, max_length=180)
    excerpt: str | None = None
    content_md: str | None = None
    cover_image_url: str | None = None
    seo_title: str | None = None
    seo_description: str | None = None
    is_published: bool | None = None
    translations: dict[str, dict[str, str]] | None = None
    version_lock: int | None = Field(default=None, ge=1)
