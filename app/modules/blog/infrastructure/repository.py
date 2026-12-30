from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.shared_kernel.domain.exceptions import (
    ConflictError,
    NotFoundError,
    ValidationError,
)
from app.shared_kernel.domain.value_objects import CompanyContext
from app.shared_kernel.infrastructure.db.session import company_session
from app.shared_kernel.infrastructure.security.sanitizers import validate_safe_url


class SqlAlchemyBlogRepository:
    def list_posts(self, ctx: CompanyContext, published_only: bool = True) -> list[dict[str, Any]]:
        query = (
            "SELECT id, slug, title, excerpt, content_md, cover_image_url, seo_title, "
            "seo_description, author_name, is_published, version_lock, published_at "
            "FROM blog_posts "
        )
        if published_only:
            query += "WHERE is_published = TRUE "
        query += "ORDER BY published_at DESC"
        with company_session(ctx) as conn:
            rows = conn.execute(text(query)).mappings().all()
            return [
                {
                    **dict(r),
                    "id": str(r["id"]),
                    "version_lock": int(r["version_lock"]),
                    "published_at": r["published_at"].isoformat(),
                }
                for r in rows
            ]

    def list_posts_paginated(
        self,
        ctx: CompanyContext,
        *,
        published_only: bool = False,
        is_published: bool | None = None,
        q: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        where_clauses = ["1=1"]
        params: dict[str, Any] = {}
        if published_only:
            where_clauses.append("is_published = TRUE")
        elif is_published is not None:
            where_clauses.append("is_published = :pub_val")
            params["pub_val"] = is_published
        clean_q = q.strip() if q else ""
        if clean_q:
            pattern = f"%{clean_q}%"
            where_clauses.append(
                "(title ILIKE :q_title OR excerpt ILIKE :q_exc OR slug ILIKE :q_slug)"
            )
            params["q_title"] = pattern
            params["q_exc"] = pattern
            params["q_slug"] = pattern

        where_sql = "WHERE " + " AND ".join(where_clauses)
        offset = (page - 1) * page_size
        with company_session(ctx) as conn:
            total_count = int(
                conn.execute(
                    text(f"SELECT COUNT(*) FROM blog_posts {where_sql}"), params
                ).scalar_one()
            )
            rows = (
                conn.execute(
                    text(
                        "SELECT id, slug, title, excerpt, content_md, cover_image_url, seo_title, "
                        "seo_description, author_name, is_published, version_lock, published_at "
                        f"FROM blog_posts {where_sql} "
                        "ORDER BY published_at DESC NULLS LAST, id ASC "
                        "LIMIT :limit_val OFFSET :offset_val"
                    ),
                    {**params, "limit_val": page_size, "offset_val": offset},
                )
                .mappings()
                .all()
            )
            items = [
                {
                    **dict(r),
                    "id": str(r["id"]),
                    "version_lock": int(r["version_lock"]),
                    "published_at": r["published_at"].isoformat(),
                }
                for r in rows
            ]
            return items, total_count

    def get_post(self, ctx: CompanyContext, post_id: UUID) -> dict[str, Any]:
        with company_session(ctx) as conn:
            row = (
                conn.execute(
                    text(
                        "SELECT id, slug, title, excerpt, content_md, cover_image_url, seo_title, "
                        "seo_description, author_name, is_published, version_lock, published_at "
                        "FROM blog_posts WHERE id = :post_id"
                    ),
                    {"post_id": post_id},
                )
                .mappings()
                .first()
            )
            if not row:
                raise NotFoundError("Blog post not found")
            return {
                **dict(row),
                "id": str(row["id"]),
                "version_lock": int(row["version_lock"]),
                "published_at": row["published_at"].isoformat(),
            }

    def get_published_post_by_slug(self, ctx: CompanyContext, slug: str) -> dict[str, Any]:
        with company_session(ctx) as conn:
            row = (
                conn.execute(
                    text(
                        "SELECT id, slug, title, excerpt, content_md, cover_image_url, seo_title, "
                        "seo_description, author_name, is_published, version_lock, published_at "
                        "FROM blog_posts "
                        "WHERE lower(slug) = lower(:slug) AND is_published = TRUE"
                    ),
                    {"slug": slug.strip()},
                )
                .mappings()
                .first()
            )
            if not row:
                raise NotFoundError(f"Blog post '{slug}' not found")
            return {
                **dict(row),
                "id": str(row["id"]),
                "version_lock": int(row["version_lock"]),
                "published_at": row["published_at"].isoformat(),
            }

    def create_post(self, ctx: CompanyContext, data: dict[str, Any]) -> dict[str, Any]:
        pid = uuid4()
        safe_cover = validate_safe_url(
            data.get("cover_image_url"), "cover_image_url", allow_relative=True
        )
        cover_url = safe_cover or ""
        try:
            with company_session(ctx) as conn:
                conn.execute(
                    text(
                        "INSERT INTO blog_posts (id, company_id, slug, title, excerpt, content_md, "
                        "cover_image_url, seo_title, seo_description, author_name, is_published) "
                        "VALUES (:id, :cid, :slug, :title, :exc, :md, :cover, :st, :sd, :auth, "
                        ":pub)"
                    ),
                    {
                        "id": pid,
                        "cid": ctx.company_id,
                        "slug": str(data["slug"]).strip().lower(),
                        "title": str(data["title"]).strip(),
                        "exc": str(data.get("excerpt", "")),
                        "md": str(data.get("content_md", "")),
                        "cover": cover_url,
                        "st": str(data.get("seo_title", "")) or str(data["title"]),
                        "sd": str(data.get("seo_description", "")) or str(data.get("excerpt", "")),
                        "auth": str(data.get("author_name", "")),
                        "pub": bool(data.get("is_published", True)),
                    },
                )
        except IntegrityError as exc:
            raise ConflictError(f"Blog slug '{data['slug']}' already exists") from exc
        return {**data, "id": str(pid), "cover_image_url": cover_url, "version_lock": 1}

    def update_post(
        self, ctx: CompanyContext, post_id: UUID, data: dict[str, Any]
    ) -> dict[str, Any]:
        with company_session(ctx) as conn:
            existing = (
                conn.execute(
                    text(
                        "SELECT id, slug, title, excerpt, content_md, cover_image_url, seo_title, "
                        "seo_description, author_name, is_published, version_lock, published_at "
                        "FROM blog_posts WHERE id = :post_id"
                    ),
                    {"post_id": post_id},
                )
                .mappings()
                .first()
            )
            if not existing:
                raise NotFoundError("Blog post not found")

            set_clauses: list[str] = []
            params: dict[str, Any] = {"post_id": post_id}

            if data.get("title") is not None:
                clean_title = str(data["title"]).strip()
                if len(clean_title) < 3 or len(clean_title) > 180:
                    raise ValidationError("Blog title must be between 3 and 180 characters")
                set_clauses.append("title = :title_val")
                params["title_val"] = clean_title

            if data.get("excerpt") is not None:
                set_clauses.append("excerpt = :exc_val")
                params["exc_val"] = str(data["excerpt"])

            if data.get("content_md") is not None:
                set_clauses.append("content_md = :md_val")
                params["md_val"] = str(data["content_md"])

            if "cover_image_url" in data:
                safe_cover = validate_safe_url(
                    data.get("cover_image_url"), "cover_image_url", allow_relative=True
                )
                set_clauses.append("cover_image_url = :cover_val")
                params["cover_val"] = safe_cover or ""

            if data.get("seo_title") is not None:
                clean_seo_title = str(data["seo_title"]).strip()
                if len(clean_seo_title) > 160:
                    raise ValidationError("seo_title must be at most 160 characters")
                set_clauses.append("seo_title = :st_val")
                params["st_val"] = clean_seo_title

            if data.get("seo_description") is not None:
                clean_seo_desc = str(data["seo_description"]).strip()
                if len(clean_seo_desc) > 300:
                    raise ValidationError("seo_description must be at most 300 characters")
                set_clauses.append("seo_description = :sd_val")
                params["sd_val"] = clean_seo_desc

            if data.get("is_published") is not None:
                set_clauses.append("is_published = :pub_val")
                params["pub_val"] = bool(data["is_published"])

            expected_version = data.get("version_lock")
            if not set_clauses:
                if expected_version is not None and int(existing["version_lock"]) != int(
                    expected_version
                ):
                    raise ConflictError(
                        f"Stale record version: expected v{expected_version}, "
                        f"current v{int(existing['version_lock'])} — reload and retry"
                    )
                return {
                    **dict(existing),
                    "id": str(existing["id"]),
                    "version_lock": int(existing["version_lock"]),
                    "published_at": existing["published_at"].isoformat(),
                }

            set_clauses.append("version_lock = version_lock + 1")
            where_sql = "WHERE id = :post_id"
            if expected_version is not None:
                where_sql += " AND version_lock = :expected_version"
                params["expected_version"] = int(expected_version)

            updated = (
                conn.execute(
                    text(
                        f"UPDATE blog_posts SET {', '.join(set_clauses)} "
                        f"{where_sql} "
                        "RETURNING id, slug, title, excerpt, content_md, cover_image_url, "
                        "seo_title, seo_description, author_name, is_published, version_lock, "
                        "published_at"
                    ),
                    params,
                )
                .mappings()
                .first()
            )
            if not updated:
                cur = (
                    conn.execute(
                        text("SELECT version_lock FROM blog_posts WHERE id = :post_id"),
                        {"post_id": post_id},
                    )
                    .mappings()
                    .first()
                )
                if cur:
                    raise ConflictError(
                        f"Stale record version: expected v{expected_version}, "
                        f"current v{int(cur['version_lock'])} — reload and retry"
                    )
                raise NotFoundError("Blog post not found")
            return {
                **dict(updated),
                "id": str(updated["id"]),
                "version_lock": int(updated["version_lock"]),
                "published_at": updated["published_at"].isoformat(),
            }

    def delete_post(self, ctx: CompanyContext, post_id: UUID) -> None:
        with company_session(ctx) as conn:
            res = conn.execute(
                text("DELETE FROM blog_posts WHERE id = :post_id"),
                {"post_id": post_id},
            )
            if res.rowcount == 0:
                raise NotFoundError("Blog post not found")
