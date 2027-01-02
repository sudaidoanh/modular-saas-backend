from __future__ import annotations

from contextlib import nullcontext
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError

from app.modules.blog.infrastructure.models import BlogPostModel
from app.shared_kernel.domain.exceptions import (
    ConflictError,
    NotFoundError,
    ValidationError,
)
from app.shared_kernel.domain.ports import TransactionHandle
from app.shared_kernel.domain.rules import (
    BLOG_TRANSLATION_FIELDS,
    normalize_translations,
    parse_translations_json,
)
from app.shared_kernel.domain.value_objects import CompanyContext
from app.shared_kernel.infrastructure.cache.cache_service import cache_service
from app.shared_kernel.infrastructure.db.orm import orm_session
from app.shared_kernel.infrastructure.db.pg_introspection import table_exists
from app.shared_kernel.infrastructure.db.session import (
    company_read_only_session,
    company_session,
    narrow_connection,
)
from app.shared_kernel.infrastructure.security.sanitizers import validate_safe_url


class SqlAlchemyBlogRepository:
    @staticmethod
    def _serialize_post(model: BlogPostModel) -> dict[str, Any]:
        return {
            "id": str(model.id),
            "slug": str(model.slug),
            "title": str(model.title),
            "excerpt": str(model.excerpt),
            "content_md": str(model.content_md),
            "cover_image_url": str(model.cover_image_url),
            "seo_title": str(model.seo_title),
            "seo_description": str(model.seo_description),
            "author_name": str(model.author_name),
            "is_published": bool(model.is_published),
            "translations": parse_translations_json(model.translations_json),
            "version_lock": int(model.version_lock),
            "published_at": model.published_at.isoformat(),
        }

    def list_posts(
        self,
        ctx: CompanyContext,
        published_only: bool = True,
        *,
        conn: TransactionHandle | None = None,
    ) -> list[dict[str, Any]]:
        narrowed = narrow_connection(conn)
        cm = nullcontext(narrowed) if narrowed is not None else company_read_only_session(ctx)
        with cm as active_conn:
            if not table_exists(active_conn, ctx.schema_name, "blog_posts"):
                return []
            stmt = select(BlogPostModel)
            if published_only:
                stmt = stmt.where(BlogPostModel.is_published.is_(True))
            models = (
                orm_session(active_conn)
                .scalars(stmt.order_by(BlogPostModel.published_at.desc()))
                .all()
            )
            return [self._serialize_post(m) for m in models]

    def list_posts_paginated(
        self,
        ctx: CompanyContext,
        *,
        published_only: bool = False,
        is_published: bool | None = None,
        q: str | None = None,
        page: int = 1,
        page_size: int = 50,
        conn: TransactionHandle | None = None,
    ) -> tuple[list[dict[str, Any]], int]:
        stmt = select(BlogPostModel)
        count_stmt = select(func.count()).select_from(BlogPostModel)
        if published_only:
            stmt = stmt.where(BlogPostModel.is_published.is_(True))
            count_stmt = count_stmt.where(BlogPostModel.is_published.is_(True))
        elif is_published is not None:
            stmt = stmt.where(BlogPostModel.is_published.is_(is_published))
            count_stmt = count_stmt.where(BlogPostModel.is_published.is_(is_published))

        clean_q = q.strip() if q else ""
        if clean_q:
            pattern = f"%{clean_q}%"
            q_cond = or_(
                BlogPostModel.title.ilike(pattern),
                BlogPostModel.excerpt.ilike(pattern),
                BlogPostModel.slug.ilike(pattern),
            )
            stmt = stmt.where(q_cond)
            count_stmt = count_stmt.where(q_cond)

        offset = (page - 1) * page_size
        narrowed = narrow_connection(conn)
        cm = nullcontext(narrowed) if narrowed is not None else company_read_only_session(ctx)
        with cm as active_conn:
            if not table_exists(active_conn, ctx.schema_name, "blog_posts"):
                return [], 0
            db = orm_session(active_conn)
            total_count = int(db.scalar(count_stmt) or 0)
            models = db.scalars(
                stmt.order_by(
                    BlogPostModel.published_at.desc().nullslast(),
                    BlogPostModel.id.asc(),
                )
                .limit(page_size)
                .offset(offset)
            ).all()
            return [self._serialize_post(m) for m in models], total_count

    def get_post(self, ctx: CompanyContext, post_id: UUID) -> dict[str, Any]:
        with company_read_only_session(ctx) as conn:
            model = orm_session(conn).scalar(
                select(BlogPostModel).where(BlogPostModel.id == post_id)
            )
            if model is None:
                raise NotFoundError("Blog post not found")
            return self._serialize_post(model)

    def get_published_post_by_slug(self, ctx: CompanyContext, slug: str) -> dict[str, Any]:
        with company_read_only_session(ctx) as conn:
            model = orm_session(conn).scalar(
                select(BlogPostModel).where(
                    func.lower(BlogPostModel.slug) == slug.strip().lower(),
                    BlogPostModel.is_published.is_(True),
                )
            )
            if model is None:
                raise NotFoundError(f"Blog post '{slug}' not found")
            return self._serialize_post(model)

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
                db = orm_session(conn)
                db.add(
                    BlogPostModel(
                        id=pid,
                        company_id=ctx.company_id,
                        slug=str(data["slug"]).strip().lower(),
                        title=str(data["title"]).strip(),
                        excerpt=str(data.get("excerpt", "")),
                        content_md=str(data.get("content_md", "")),
                        cover_image_url=cover_url,
                        seo_title=str(data.get("seo_title", "")) or str(data["title"]),
                        seo_description=str(data.get("seo_description", ""))
                        or str(data.get("excerpt", "")),
                        author_name=str(data.get("author_name", "")),
                        is_published=bool(data.get("is_published", True)),
                        translations_json=normalized_translations,
                    )
                )
                db.flush()
        except IntegrityError as exc:
            raise ConflictError(f"Blog slug '{data['slug']}' already exists") from exc
        cache_service.delete_pattern("public_portal", f"{ctx.company_id}:*")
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
            db = orm_session(conn)
            existing = db.scalar(select(BlogPostModel).where(BlogPostModel.id == post_id))
            if existing is None:
                raise NotFoundError("Blog post not found")

            values: dict[str, Any] = {}

            if data.get("title") is not None:
                clean_title = str(data["title"]).strip()
                if len(clean_title) < 3 or len(clean_title) > 180:
                    raise ValidationError("Blog title must be between 3 and 180 characters")
                values["title"] = clean_title

            if data.get("excerpt") is not None:
                values["excerpt"] = str(data["excerpt"])

            if data.get("content_md") is not None:
                values["content_md"] = str(data["content_md"])

            if "cover_image_url" in data:
                safe_cover = validate_safe_url(
                    data.get("cover_image_url"), "cover_image_url", allow_relative=True
                )
                values["cover_image_url"] = safe_cover or ""

            if data.get("seo_title") is not None:
                clean_seo_title = str(data["seo_title"]).strip()
                if len(clean_seo_title) > 160:
                    raise ValidationError("seo_title must be at most 160 characters")
                values["seo_title"] = clean_seo_title

            if data.get("seo_description") is not None:
                clean_seo_desc = str(data["seo_description"]).strip()
                if len(clean_seo_desc) > 300:
                    raise ValidationError("seo_description must be at most 300 characters")
                values["seo_description"] = clean_seo_desc

            if data.get("is_published") is not None:
                values["is_published"] = bool(data["is_published"])

            if "translations" in data and data["translations"] is not None:
                values["translations_json"] = normalize_translations(
                    data["translations"], BLOG_TRANSLATION_FIELDS
                )

            expected_version = data.get("version_lock")
            if not values:
                if expected_version is not None and int(existing.version_lock) != int(
                    expected_version
                ):
                    raise ConflictError(
                        f"Stale record version: expected v{expected_version}, "
                        f"current v{int(existing.version_lock)} — reload and retry"
                    )
                return self._serialize_post(existing)

            values["version_lock"] = BlogPostModel.version_lock + 1
            upd_stmt = update(BlogPostModel).where(BlogPostModel.id == post_id)
            if expected_version is not None:
                upd_stmt = upd_stmt.where(BlogPostModel.version_lock == int(expected_version))
            updated = db.scalar(
                upd_stmt.values(**values).returning(BlogPostModel),
                execution_options={"populate_existing": True},
            )
            if updated is None:
                cur_ver = db.scalar(
                    select(BlogPostModel.version_lock).where(BlogPostModel.id == post_id)
                )
                if cur_ver is not None:
                    raise ConflictError(
                        f"Stale record version: expected v{expected_version}, "
                        f"current v{int(cur_ver)} — reload and retry"
                    )
                raise NotFoundError("Blog post not found")
            result = self._serialize_post(updated)
        cache_service.delete_pattern("public_portal", f"{ctx.company_id}:*")
        return result

    def delete_post(self, ctx: CompanyContext, post_id: UUID) -> None:
        with company_session(ctx) as conn:
            deleted = orm_session(conn).scalar(
                delete(BlogPostModel).where(BlogPostModel.id == post_id).returning(BlogPostModel.id)
            )
            if deleted is None:
                raise NotFoundError("Blog post not found")
        cache_service.delete_pattern("public_portal", f"{ctx.company_id}:*")

    def list_public_sitemap_posts(
        self,
        ctx: CompanyContext,
        *,
        conn: TransactionHandle | None = None,
    ) -> list[dict[str, Any]]:
        narrowed = narrow_connection(conn)
        cm = nullcontext(narrowed) if narrowed is not None else company_read_only_session(ctx)
        with cm as active_conn:
            if not table_exists(active_conn, ctx.schema_name, "blog_posts"):
                return []
            rows = (
                orm_session(active_conn)
                .execute(
                    select(BlogPostModel.slug, BlogPostModel.published_at)
                    .where(BlogPostModel.is_published.is_(True))
                    .order_by(BlogPostModel.published_at.desc())
                )
                .all()
            )
            return [{"slug": str(r[0]), "published_at": r[1].isoformat()} for r in rows]

    def count_posts(
        self,
        ctx: CompanyContext,
        *,
        conn: TransactionHandle | None = None,
    ) -> int:
        narrowed = narrow_connection(conn)
        cm = nullcontext(narrowed) if narrowed is not None else company_read_only_session(ctx)
        with cm as active_conn:
            if not table_exists(active_conn, ctx.schema_name, "blog_posts"):
                return 0
            return int(
                orm_session(active_conn).scalar(select(func.count()).select_from(BlogPostModel))
                or 0
            )
