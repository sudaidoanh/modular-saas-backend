from __future__ import annotations

import json
from contextlib import nullcontext
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Connection, RowMapping, text
from sqlalchemy.exc import IntegrityError

from app.shared_kernel.domain.exceptions import (
    ConflictError,
    NotFoundError,
    ValidationError,
)
from app.shared_kernel.domain.rules import (
    BLOG_TRANSLATION_FIELDS,
    normalize_translations,
    parse_translations_json,
)
from app.shared_kernel.domain.value_objects import CompanyContext
from app.shared_kernel.infrastructure.db.pg_introspection import table_exists
from app.shared_kernel.infrastructure.db.session import company_session
from app.shared_kernel.infrastructure.security.sanitizers import validate_safe_url

_BLOG_COLUMNS = (
    "id, slug, title, excerpt, content_md, cover_image_url, seo_title, "
    "seo_description, author_name, is_published, translations_json, version_lock, published_at"
)


class SqlAlchemyBlogRepository:
    @staticmethod
    def _serialize_post(row: RowMapping) -> dict[str, Any]:
        return {
            "id": str(row["id"]),
            "slug": str(row["slug"]),
            "title": str(row["title"]),
            "excerpt": str(row["excerpt"]),
            "content_md": str(row["content_md"]),
            "cover_image_url": str(row["cover_image_url"]),
            "seo_title": str(row["seo_title"]),
            "seo_description": str(row["seo_description"]),
            "author_name": str(row["author_name"]),
            "is_published": bool(row["is_published"]),
            "translations": parse_translations_json(row["translations_json"]),
            "version_lock": int(row["version_lock"]),
            "published_at": row["published_at"].isoformat(),
        }

    def list_posts(
        self,
        ctx: CompanyContext,
        published_only: bool = True,
        *,
        conn: Connection | None = None,
    ) -> list[dict[str, Any]]:
        query = f"SELECT {_BLOG_COLUMNS} FROM blog_posts "
        if published_only:
            query += "WHERE is_published = TRUE "
        query += "ORDER BY published_at DESC"
        cm = nullcontext(conn) if conn is not None else company_session(ctx)
        with cm as active_conn:
            if not table_exists(active_conn, ctx.schema_name, "blog_posts"):
                return []
            rows = active_conn.execute(text(query)).mappings().all()
            return [self._serialize_post(r) for r in rows]

    def list_posts_paginated(
        self,
        ctx: CompanyContext,
        *,
        published_only: bool = False,
        is_published: bool | None = None,
        q: str | None = None,
        page: int = 1,
        page_size: int = 50,
        conn: Connection | None = None,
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
        cm = nullcontext(conn) if conn is not None else company_session(ctx)
        with cm as active_conn:
            if not table_exists(active_conn, ctx.schema_name, "blog_posts"):
                return [], 0
            total_count = int(
                active_conn.execute(
                    text(f"SELECT COUNT(*) FROM blog_posts {where_sql}"), params
                ).scalar_one()
            )
            rows = (
                active_conn.execute(
                    text(
                        f"SELECT {_BLOG_COLUMNS} FROM blog_posts {where_sql} "
                        "ORDER BY published_at DESC NULLS LAST, id ASC "
                        "LIMIT :limit_val OFFSET :offset_val"
                    ),
                    {**params, "limit_val": page_size, "offset_val": offset},
                )
                .mappings()
                .all()
            )
            return [self._serialize_post(r) for r in rows], total_count

    def get_post(self, ctx: CompanyContext, post_id: UUID) -> dict[str, Any]:
        with company_session(ctx) as conn:
            row = (
                conn.execute(
                    text(f"SELECT {_BLOG_COLUMNS} FROM blog_posts WHERE id = :post_id"),
                    {"post_id": post_id},
                )
                .mappings()
                .first()
            )
            if not row:
                raise NotFoundError("Blog post not found")
            return self._serialize_post(row)

    def get_published_post_by_slug(self, ctx: CompanyContext, slug: str) -> dict[str, Any]:
        with company_session(ctx) as conn:
            row = (
                conn.execute(
                    text(
                        f"SELECT {_BLOG_COLUMNS} FROM blog_posts "
                        "WHERE lower(slug) = lower(:slug) AND is_published = TRUE"
                    ),
                    {"slug": slug.strip()},
                )
                .mappings()
                .first()
            )
            if not row:
                raise NotFoundError(f"Blog post '{slug}' not found")
            return self._serialize_post(row)

    def create_post(self, ctx: CompanyContext, data: dict[str, Any]) -> dict[str, Any]:
        pid = uuid4()
        safe_cover = validate_safe_url(
            data.get("cover_image_url"), "cover_image_url", allow_relative=True
        )
        cover_url = safe_cover or ""
        normalized_translations = normalize_translations(
            data.get("translations"), BLOG_TRANSLATION_FIELDS
        )
        try:
            with company_session(ctx) as conn:
                conn.execute(
                    text(
                        "INSERT INTO blog_posts (id, company_id, slug, title, excerpt, content_md, "
                        "cover_image_url, seo_title, seo_description, author_name, is_published, "
                        "translations_json) "
                        "VALUES (:id, :cid, :slug, :title, :exc, :md, :cover, :st, :sd, :auth, "
                        ":pub, CAST(:trans AS jsonb))"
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
                        "trans": json.dumps(normalized_translations),
                    },
                )
        except IntegrityError as exc:
            raise ConflictError(f"Blog slug '{data['slug']}' already exists") from exc
        return {
            **data,
            "id": str(pid),
            "cover_image_url": cover_url,
            "translations": normalized_translations,
            "version_lock": 1,
        }

    def update_post(
        self, ctx: CompanyContext, post_id: UUID, data: dict[str, Any]
    ) -> dict[str, Any]:
        with company_session(ctx) as conn:
            existing = (
                conn.execute(
                    text(f"SELECT {_BLOG_COLUMNS} FROM blog_posts WHERE id = :post_id"),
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

            if "translations" in data and data["translations"] is not None:
                norm_trans = normalize_translations(data["translations"], BLOG_TRANSLATION_FIELDS)
                set_clauses.append("translations_json = CAST(:trans_val AS jsonb)")
                params["trans_val"] = json.dumps(norm_trans)

            expected_version = data.get("version_lock")
            if not set_clauses:
                if expected_version is not None and int(existing["version_lock"]) != int(
                    expected_version
                ):
                    raise ConflictError(
                        f"Stale record version: expected v{expected_version}, "
                        f"current v{int(existing['version_lock'])} — reload and retry"
                    )
                return self._serialize_post(existing)

            set_clauses.append("version_lock = version_lock + 1")
            where_sql = "WHERE id = :post_id"
            if expected_version is not None:
                where_sql += " AND version_lock = :expected_version"
                params["expected_version"] = int(expected_version)

            updated = (
                conn.execute(
                    text(
                        f"UPDATE blog_posts SET {', '.join(set_clauses)} "
                        f"{where_sql} RETURNING {_BLOG_COLUMNS}"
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
            return self._serialize_post(updated)

    def delete_post(self, ctx: CompanyContext, post_id: UUID) -> None:
        with company_session(ctx) as conn:
            res = conn.execute(
                text("DELETE FROM blog_posts WHERE id = :post_id"),
                {"post_id": post_id},
            )
            if res.rowcount == 0:
                raise NotFoundError("Blog post not found")

    def list_public_sitemap_posts(
        self,
        ctx: CompanyContext,
        *,
        conn: Connection | None = None,
    ) -> list[dict[str, Any]]:
        def _query(active_conn: Connection) -> list[dict[str, Any]]:
            if not table_exists(active_conn, ctx.schema_name, "blog_posts"):
                return []
            rows = (
                active_conn.execute(
                    text(
                        "SELECT slug, published_at FROM blog_posts "
                        "WHERE is_published = TRUE ORDER BY published_at DESC"
                    )
                )
                .mappings()
                .all()
            )
            return [
                {"slug": str(r["slug"]), "published_at": r["published_at"].isoformat()}
                for r in rows
            ]

        if conn is not None:
            return _query(conn)
        with company_session(ctx) as session_conn:
            return _query(session_conn)

    def count_posts(
        self,
        ctx: CompanyContext,
        *,
        conn: Connection | None = None,
    ) -> int:
        def _query(active_conn: Connection) -> int:
            if not table_exists(active_conn, ctx.schema_name, "blog_posts"):
                return 0
            return int(active_conn.execute(text("SELECT COUNT(*) FROM blog_posts")).scalar_one())

        if conn is not None:
            return _query(conn)
        with company_session(ctx) as session_conn:
            return _query(session_conn)
