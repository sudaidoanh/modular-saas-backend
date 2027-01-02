from __future__ import annotations

from collections.abc import Sequence
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Connection, func, insert, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError

from app.organization.branches.domain.rules import assert_branch_quota_available
from app.organization.branches.infrastructure.models import BranchModel
from app.shared_kernel.domain.exceptions import ConflictError, NotFoundError, ValidationError
from app.shared_kernel.domain.ports import TransactionHandle
from app.shared_kernel.domain.rules import (
    BRANCH_TRANSLATION_FIELDS,
    normalize_translations,
    parse_translations_json,
)
from app.shared_kernel.domain.value_objects import CompanyContext
from app.shared_kernel.infrastructure.cache.cache_service import (
    cache_service,
    invalidate_after_commit,
)
from app.shared_kernel.infrastructure.db.orm import orm_session
from app.shared_kernel.infrastructure.db.session import (
    company_read_only_session,
    company_session,
    narrow_connection,
)


class SqlAlchemyBranchRepository:
    @staticmethod
    def _serialize_branch(model: BranchModel) -> dict[str, Any]:
        return {
            "id": str(model.id),
            "code": str(model.code),
            "name": str(model.name),
            "city": str(model.city),
            "address": str(model.address),
            "description": str(model.description or ""),
            "manager_name": str(model.manager_name),
            "is_headquarters": bool(model.is_headquarters),
            "is_active": bool(model.is_active),
            "translations": parse_translations_json(model.translations_json),
            "version_lock": int(model.version_lock),
            "created_at": model.created_at.isoformat(),
        }

    @staticmethod
    def _get_branch_or_404(conn: Connection, branch_id: UUID) -> BranchModel:
        model = orm_session(conn).scalar(select(BranchModel).where(BranchModel.id == branch_id))
        if model is None:
            raise NotFoundError(f"Branch '{branch_id}' not found")
        return model

    @staticmethod
    def _assert_can_deactivate(conn: Connection, branch: BranchModel, branch_id: UUID) -> None:
        if bool(branch.is_headquarters):
            raise ValidationError("Headquarters branch cannot be archived")
        other_active = int(
            orm_session(conn).scalar(
                select(func.count())
                .select_from(BranchModel)
                .where(BranchModel.is_active.is_(True), BranchModel.id != branch_id)
            )
            or 0
        )
        if other_active == 0:
            raise ValidationError("Cannot archive the last active branch")

    def get_branch(self, ctx: CompanyContext, branch_id: UUID) -> dict[str, Any]:
        with company_read_only_session(ctx) as conn:
            return self._serialize_branch(self._get_branch_or_404(conn, branch_id))

    def get_branch_by_id(
        self,
        ctx: CompanyContext,
        branch_id: UUID,
        *,
        conn: TransactionHandle | None = None,
    ) -> dict[str, Any] | None:
        sa_conn = narrow_connection(conn)

        def _query(active_conn: Connection) -> dict[str, Any] | None:
            model = orm_session(active_conn).scalar(
                select(BranchModel).where(BranchModel.id == branch_id)
            )
            return self._serialize_branch(model) if model is not None else None

        if sa_conn is not None:
            return _query(sa_conn)
        with company_read_only_session(ctx) as session_conn:
            return _query(session_conn)

    def get_branches_by_ids(
        self,
        ctx: CompanyContext,
        branch_ids: Sequence[UUID],
        *,
        conn: TransactionHandle | None = None,
    ) -> dict[UUID, dict[str, Any]]:
        sa_conn = narrow_connection(conn)
        unique_ids = list(dict.fromkeys(branch_ids))
        if not unique_ids:
            return {}

        def _query(active_conn: Connection) -> dict[UUID, dict[str, Any]]:
            models = (
                orm_session(active_conn)
                .scalars(select(BranchModel).where(BranchModel.id.in_(unique_ids)))
                .all()
            )
            return {model.id: self._serialize_branch(model) for model in models}

        if sa_conn is not None:
            return _query(sa_conn)
        with company_read_only_session(ctx) as session_conn:
            return _query(session_conn)

    def search_branch_ids(
        self,
        ctx: CompanyContext,
        *,
        q: str,
        conn: TransactionHandle | None = None,
    ) -> list[UUID]:
        sa_conn = narrow_connection(conn)
        clean_q = q.strip()
        if not clean_q:
            return []
        pattern = f"%{clean_q}%"

        def _query(active_conn: Connection) -> list[UUID]:
            return list(
                orm_session(active_conn)
                .scalars(select(BranchModel.id).where(BranchModel.name.ilike(pattern)))
                .all()
            )

        if sa_conn is not None:
            return _query(sa_conn)
        with company_read_only_session(ctx) as session_conn:
            return _query(session_conn)

    def list_branches(
        self,
        ctx: CompanyContext,
        *,
        conn: TransactionHandle | None = None,
    ) -> list[dict[str, Any]]:
        sa_conn = narrow_connection(conn)

        def _query(active_conn: Connection) -> list[dict[str, Any]]:
            models = (
                orm_session(active_conn)
                .scalars(
                    select(BranchModel).order_by(
                        BranchModel.is_headquarters.desc(),
                        BranchModel.created_at.asc(),
                    )
                )
                .all()
            )
            return [self._serialize_branch(m) for m in models]

        if sa_conn is not None:
            return _query(sa_conn)
        with company_read_only_session(ctx) as session_conn:
            return _query(session_conn)

    def list_active_branches(
        self,
        ctx: CompanyContext,
        *,
        conn: TransactionHandle | None = None,
    ) -> list[dict[str, Any]]:
        sa_conn = narrow_connection(conn)

        def _query(active_conn: Connection) -> list[dict[str, Any]]:
            models = (
                orm_session(active_conn)
                .scalars(
                    select(BranchModel)
                    .where(BranchModel.is_active.is_(True))
                    .order_by(
                        BranchModel.is_headquarters.desc(),
                        BranchModel.created_at.asc(),
                    )
                )
                .all()
            )
            return [self._serialize_branch(m) for m in models]

        if sa_conn is not None:
            return _query(sa_conn)
        with company_read_only_session(ctx) as session_conn:
            return _query(session_conn)

    def count_branches(
        self,
        ctx: CompanyContext,
        *,
        conn: TransactionHandle | None = None,
    ) -> int:
        sa_conn = narrow_connection(conn)

        def _query(active_conn: Connection) -> int:
            return int(
                orm_session(active_conn).scalar(select(func.count()).select_from(BranchModel)) or 0
            )

        if sa_conn is not None:
            return _query(sa_conn)
        with company_read_only_session(ctx) as session_conn:
            return _query(session_conn)

    def count_active_branches(
        self,
        ctx: CompanyContext,
        *,
        conn: TransactionHandle | None = None,
    ) -> int:
        sa_conn = narrow_connection(conn)

        def _query(active_conn: Connection) -> int:
            return int(
                orm_session(active_conn).scalar(
                    select(func.count())
                    .select_from(BranchModel)
                    .where(BranchModel.is_active.is_(True))
                )
                or 0
            )

        if sa_conn is not None:
            return _query(sa_conn)
        with company_read_only_session(ctx) as session_conn:
            return _query(session_conn)

    def list_branches_paginated(
        self,
        ctx: CompanyContext,
        *,
        q: str | None = None,
        status: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        stmt = select(BranchModel)
        count_stmt = select(func.count()).select_from(BranchModel)

        clean_q = q.strip() if q else ""
        if clean_q:
            pattern = f"%{clean_q}%"
            q_cond = or_(
                BranchModel.name.ilike(pattern),
                BranchModel.code.ilike(pattern),
                BranchModel.city.ilike(pattern),
            )
            stmt = stmt.where(q_cond)
            count_stmt = count_stmt.where(q_cond)

        clean_status = status.strip().lower() if status else ""
        if clean_status:
            if clean_status == "active":
                stmt = stmt.where(BranchModel.is_active.is_(True))
                count_stmt = count_stmt.where(BranchModel.is_active.is_(True))
            elif clean_status in {"inactive", "archived"}:
                stmt = stmt.where(BranchModel.is_active.is_(False))
                count_stmt = count_stmt.where(BranchModel.is_active.is_(False))
            else:
                return [], 0

        offset = (page - 1) * page_size
        with company_read_only_session(ctx) as conn:
            db = orm_session(conn)
            total_count = int(db.scalar(count_stmt) or 0)
            models = db.scalars(
                stmt.order_by(
                    BranchModel.is_headquarters.desc(),
                    BranchModel.created_at.asc(),
                    BranchModel.id.asc(),
                )
                .limit(page_size)
                .offset(offset)
            ).all()
            return [self._serialize_branch(m) for m in models], total_count

    def create_branch(self, ctx: CompanyContext, data: dict[str, Any]) -> dict[str, Any]:
        bid = uuid4()
        clean_desc = str(data.get("description", "")).strip()
        normalized_translations = normalize_translations(
            data.get("translations"), BRANCH_TRANSLATION_FIELDS
        )
        try:
            with company_session(ctx) as conn:
                conn.execute(
                    select(
                        func.pg_advisory_xact_lock(
                            func.hashtextextended(f"branch_quota:{ctx.company_id}", 0)
                        )
                    )
                )
                db = orm_session(conn)
                current_count = int(
                    db.scalar(
                        select(func.count())
                        .select_from(BranchModel)
                        .where(BranchModel.is_active.is_(True))
                    )
                    or 0
                )
                assert_branch_quota_available(
                    current_count, ctx.max_branches, plan_code=ctx.plan_code
                )
                db.execute(
                    insert(BranchModel).values(
                        id=bid,
                        company_id=ctx.company_id,
                        code=str(data["code"]).strip().upper(),
                        name=str(data["name"]).strip(),
                        city=str(data.get("city", "")).strip(),
                        address=str(data.get("address", "")).strip(),
                        description=clean_desc,
                        manager_name=str(data.get("manager_name", "")).strip(),
                        is_headquarters=bool(data.get("is_headquarters", False)),
                        translations_json=normalized_translations,
                    )
                )
        except IntegrityError as exc:
            raise ConflictError(f"Branch code '{data['code']}' already exists") from exc
        cache_service.delete_pattern("public_portal", f"{ctx.company_id}:*")
        return {
            **data,
            "id": str(bid),
            "code": str(data["code"]).strip().upper(),
            "description": clean_desc,
            "translations": normalized_translations,
            "version_lock": 1,
        }

    def update_branch(
        self, ctx: CompanyContext, branch_id: UUID, data: dict[str, Any]
    ) -> dict[str, Any]:
        with company_session(ctx) as conn:
            db = orm_session(conn)
            existing = self._get_branch_or_404(conn, branch_id)

            if data.get("is_active") is False:
                self._assert_can_deactivate(conn, existing, branch_id)
            elif data.get("is_active") is True and not bool(existing.is_active):
                conn.execute(
                    select(
                        func.pg_advisory_xact_lock(
                            func.hashtextextended(f"branch_quota:{ctx.company_id}", 0)
                        )
                    )
                )
                active_count = int(
                    db.scalar(
                        select(func.count())
                        .select_from(BranchModel)
                        .where(BranchModel.is_active.is_(True))
                    )
                    or 0
                )
                assert_branch_quota_available(
                    active_count, ctx.max_branches, plan_code=ctx.plan_code
                )

            values: dict[str, Any] = {}
            if data.get("name") is not None:
                clean_name = str(data["name"]).strip()
                if len(clean_name) < 2:
                    raise ValidationError("Branch name must be at least 2 characters")
                values["name"] = clean_name

            for col in ("city", "address", "description", "manager_name"):
                if data.get(col) is not None:
                    values[col] = str(data[col]).strip()

            if data.get("is_active") is not None:
                if not isinstance(data["is_active"], bool):
                    raise ValidationError("is_active must be a boolean")
                values["is_active"] = data["is_active"]

            if "translations" in data and data["translations"] is not None:
                values["translations_json"] = normalize_translations(
                    data["translations"], BRANCH_TRANSLATION_FIELDS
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
                return self._serialize_branch(existing)

            stmt = update(BranchModel).where(BranchModel.id == branch_id)
            if expected_version is not None:
                stmt = stmt.where(BranchModel.version_lock == int(expected_version))
            updated = db.scalar(
                stmt.values(**values, version_lock=BranchModel.version_lock + 1).returning(
                    BranchModel
                )
            )

            if updated is None:
                current_version = db.scalar(
                    select(BranchModel.version_lock).where(BranchModel.id == branch_id)
                )
                if current_version is not None:
                    raise ConflictError(
                        f"Stale record version: expected v{expected_version}, "
                        f"current v{int(current_version)} — reload and retry"
                    )
                raise NotFoundError(f"Branch '{branch_id}' not found")
            result = self._serialize_branch(updated)
        cache_service.delete_pattern("public_portal", f"{ctx.company_id}:*")
        return result

    def archive_branch(self, ctx: CompanyContext, branch_id: UUID) -> dict[str, Any]:
        with company_session(ctx) as conn:
            branch = self._get_branch_or_404(conn, branch_id)
            self._assert_can_deactivate(conn, branch, branch_id)
            archived = (
                orm_session(conn)
                .scalars(
                    update(BranchModel)
                    .where(BranchModel.id == branch_id)
                    .values(is_active=False, version_lock=BranchModel.version_lock + 1)
                    .returning(BranchModel)
                )
                .one()
            )
            result = self._serialize_branch(archived)
        cache_service.delete_pattern("public_portal", f"{ctx.company_id}:*")
        return result

    def get_default_branch(
        self,
        ctx: CompanyContext,
        *,
        conn: TransactionHandle | None = None,
    ) -> dict[str, Any] | None:
        sa_conn = narrow_connection(conn)

        def _query(active_conn: Connection) -> dict[str, Any] | None:
            model = orm_session(active_conn).scalar(
                select(BranchModel)
                .where(BranchModel.is_active.is_(True))
                .order_by(BranchModel.is_headquarters.desc(), BranchModel.created_at.asc())
                .limit(1)
            )
            return self._serialize_branch(model) if model is not None else None

        if sa_conn is not None:
            return _query(sa_conn)
        with company_read_only_session(ctx) as session_conn:
            return _query(session_conn)

    def ensure_default_branch(
        self,
        ctx: CompanyContext,
        *,
        conn: TransactionHandle | None = None,
    ) -> dict[str, Any]:
        sa_conn = narrow_connection(conn)

        def _ensure(active_conn: Connection) -> dict[str, Any]:
            existing = self.get_default_branch(ctx, conn=active_conn)
            if existing is not None:
                return existing

            bid = uuid4()
            orm_session(active_conn).execute(
                pg_insert(BranchModel)
                .values(
                    id=bid,
                    company_id=ctx.company_id,
                    code="HQ",
                    name=f"{ctx.name} HQ",
                    city="",
                    address="",
                    description="",
                    manager_name="",
                    is_headquarters=True,
                    is_active=True,
                    translations_json={},
                )
                .on_conflict_do_nothing(index_elements=[BranchModel.code])
            )
            ensured = self.get_default_branch(ctx, conn=active_conn)
            if ensured is None:
                raise ValidationError("Company has no active branches configured")
            return ensured

        if sa_conn is not None:
            result = _ensure(sa_conn)
            invalidate_after_commit(
                sa_conn, delete_pattern=("public_portal", f"{ctx.company_id}:*")
            )
            return result
        with company_session(ctx) as session_conn:
            result = _ensure(session_conn)
        cache_service.delete_pattern("public_portal", f"{ctx.company_id}:*")
        return result

    def get_default_branch_id(self, ctx: CompanyContext) -> UUID:
        default = self.get_default_branch(ctx)
        if default is None:
            raise ValidationError("Company has no active branches configured")
        return UUID(str(default["id"]))
