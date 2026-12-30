from __future__ import annotations

import json
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Connection, RowMapping, text
from sqlalchemy.exc import IntegrityError

from app.shared_kernel.domain.exceptions import ConflictError, NotFoundError, ValidationError
from app.shared_kernel.domain.rules import (
    BRANCH_TRANSLATION_FIELDS,
    normalize_translations,
    parse_translations_json,
)
from app.shared_kernel.domain.value_objects import CompanyContext
from app.shared_kernel.infrastructure.db.session import company_session

_BRANCH_COLUMNS = (
    "id, code, name, city, address, description, manager_name, is_headquarters, is_active, "
    "translations_json, version_lock, created_at"
)


class SqlAlchemyBranchRepository:
    @staticmethod
    def _serialize_branch(row: RowMapping) -> dict[str, Any]:
        return {
            "id": str(row["id"]),
            "code": str(row["code"]),
            "name": str(row["name"]),
            "city": str(row["city"]),
            "address": str(row["address"]),
            "description": str(row["description"] or ""),
            "manager_name": str(row["manager_name"]),
            "is_headquarters": bool(row["is_headquarters"]),
            "is_active": bool(row["is_active"]),
            "translations": parse_translations_json(row["translations_json"]),
            "version_lock": int(row["version_lock"]),
            "created_at": row["created_at"].isoformat(),
        }

    @staticmethod
    def _get_branch_or_404(conn: Connection, branch_id: UUID) -> RowMapping:
        row = (
            conn.execute(
                text(f"SELECT {_BRANCH_COLUMNS} FROM branches WHERE id = :id"),
                {"id": branch_id},
            )
            .mappings()
            .first()
        )
        if not row:
            raise NotFoundError(f"Branch '{branch_id}' not found")
        return row

    @staticmethod
    def _assert_can_deactivate(conn: Connection, branch: RowMapping, branch_id: UUID) -> None:
        if bool(branch["is_headquarters"]):
            raise ValidationError("Headquarters branch cannot be archived")
        other_active = int(
            conn.execute(
                text("SELECT COUNT(*) FROM branches WHERE is_active = TRUE AND id <> :id"),
                {"id": branch_id},
            ).scalar_one()
        )
        if other_active == 0:
            raise ValidationError("Cannot archive the last active branch")

    def get_branch(self, ctx: CompanyContext, branch_id: UUID) -> dict[str, Any]:
        with company_session(ctx) as conn:
            return self._serialize_branch(self._get_branch_or_404(conn, branch_id))

    def list_branches(self, ctx: CompanyContext) -> list[dict[str, Any]]:
        with company_session(ctx) as conn:
            rows = (
                conn.execute(
                    text(
                        f"SELECT {_BRANCH_COLUMNS} FROM branches "
                        "ORDER BY is_headquarters DESC, created_at ASC"
                    )
                )
                .mappings()
                .all()
            )
            return [self._serialize_branch(r) for r in rows]

    def list_branches_paginated(
        self,
        ctx: CompanyContext,
        *,
        q: str | None = None,
        status: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        where_clauses = ["1=1"]
        params: dict[str, Any] = {}
        clean_q = q.strip() if q else ""
        if clean_q:
            pattern = f"%{clean_q}%"
            where_clauses.append("(name ILIKE :q_name OR code ILIKE :q_code OR city ILIKE :q_city)")
            params["q_name"] = pattern
            params["q_code"] = pattern
            params["q_city"] = pattern
        clean_status = status.strip().lower() if status else ""
        if clean_status:
            if clean_status == "active":
                where_clauses.append("is_active = TRUE")
            elif clean_status in {"inactive", "archived"}:
                where_clauses.append("is_active = FALSE")
            else:
                where_clauses.append("1=0")

        where_sql = "WHERE " + " AND ".join(where_clauses)
        offset = (page - 1) * page_size
        with company_session(ctx) as conn:
            total_count = int(
                conn.execute(
                    text(f"SELECT COUNT(*) FROM branches {where_sql}"), params
                ).scalar_one()
            )
            rows = (
                conn.execute(
                    text(
                        f"SELECT {_BRANCH_COLUMNS} FROM branches {where_sql} "
                        "ORDER BY is_headquarters DESC, created_at ASC, id ASC "
                        "LIMIT :limit_val OFFSET :offset_val"
                    ),
                    {**params, "limit_val": page_size, "offset_val": offset},
                )
                .mappings()
                .all()
            )
            return [self._serialize_branch(r) for r in rows], total_count

    def create_branch(self, ctx: CompanyContext, data: dict[str, Any]) -> dict[str, Any]:
        bid = uuid4()
        clean_desc = str(data.get("description", "")).strip()
        normalized_translations = normalize_translations(
            data.get("translations"), BRANCH_TRANSLATION_FIELDS
        )
        try:
            with company_session(ctx) as conn:
                current_count = int(
                    conn.execute(
                        text("SELECT COUNT(*) FROM branches WHERE is_active = TRUE")
                    ).scalar_one()
                )
                if current_count >= ctx.max_branches:
                    raise ValidationError(
                        f"Branch limit reached ({ctx.max_branches}) for plan '{ctx.plan_code}'. "
                        "Upgrade your subscription plan to add more branches."
                    )
                conn.execute(
                    text(
                        "INSERT INTO branches (id, company_id, code, name, city, address, "
                        "description, manager_name, is_headquarters, translations_json) "
                        "VALUES (:id, :cid, :code, :name, :city, :addr, :desc, :mgr, :hq, "
                        "CAST(:trans AS jsonb))"
                    ),
                    {
                        "id": bid,
                        "cid": ctx.company_id,
                        "code": str(data["code"]).strip().upper(),
                        "name": str(data["name"]).strip(),
                        "city": str(data.get("city", "")).strip(),
                        "addr": str(data.get("address", "")).strip(),
                        "desc": clean_desc,
                        "mgr": str(data.get("manager_name", "")).strip(),
                        "hq": bool(data.get("is_headquarters", False)),
                        "trans": json.dumps(normalized_translations),
                    },
                )
        except IntegrityError as exc:
            raise ConflictError(f"Branch code '{data['code']}' already exists") from exc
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
            existing = self._get_branch_or_404(conn, branch_id)

            if data.get("is_active") is False:
                self._assert_can_deactivate(conn, existing, branch_id)
            elif data.get("is_active") is True and not bool(existing["is_active"]):
                active_count = int(
                    conn.execute(
                        text("SELECT COUNT(*) FROM branches WHERE is_active = TRUE")
                    ).scalar_one()
                )
                if active_count >= ctx.max_branches:
                    raise ValidationError(
                        f"Branch limit reached ({ctx.max_branches}) for plan '{ctx.plan_code}'. "
                        "Upgrade your subscription plan to add more branches."
                    )

            set_clauses: list[str] = []
            params: dict[str, Any] = {"branch_id": branch_id}

            if data.get("name") is not None:
                clean_name = str(data["name"]).strip()
                if len(clean_name) < 2:
                    raise ValidationError("Branch name must be at least 2 characters")
                set_clauses.append("name = :name_val")
                params["name_val"] = clean_name

            for col, param_name in (
                ("city", "city_val"),
                ("address", "addr_val"),
                ("description", "desc_val"),
                ("manager_name", "mgr_val"),
            ):
                if data.get(col) is not None:
                    set_clauses.append(f"{col} = :{param_name}")
                    params[param_name] = str(data[col]).strip()

            if data.get("is_active") is not None:
                if not isinstance(data["is_active"], bool):
                    raise ValidationError("is_active must be a boolean")
                set_clauses.append("is_active = :active_val")
                params["active_val"] = data["is_active"]

            if "translations" in data and data["translations"] is not None:
                norm_trans = normalize_translations(data["translations"], BRANCH_TRANSLATION_FIELDS)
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
                return self._serialize_branch(existing)

            set_clauses.append("version_lock = version_lock + 1")
            where_sql = "WHERE id = :branch_id"
            if expected_version is not None:
                where_sql += " AND version_lock = :expected_version"
                params["expected_version"] = int(expected_version)

            updated = (
                conn.execute(
                    text(
                        f"UPDATE branches SET {', '.join(set_clauses)} "
                        f"{where_sql} RETURNING {_BRANCH_COLUMNS}"
                    ),
                    params,
                )
                .mappings()
                .first()
            )
            if not updated:
                current_row = (
                    conn.execute(
                        text("SELECT version_lock FROM branches WHERE id = :branch_id"),
                        {"branch_id": branch_id},
                    )
                    .mappings()
                    .first()
                )
                if current_row:
                    raise ConflictError(
                        f"Stale record version: expected v{expected_version}, "
                        f"current v{int(current_row['version_lock'])} — reload and retry"
                    )
                raise NotFoundError(f"Branch '{branch_id}' not found")
            return self._serialize_branch(updated)

    def archive_branch(self, ctx: CompanyContext, branch_id: UUID) -> dict[str, Any]:
        with company_session(ctx) as conn:
            branch = self._get_branch_or_404(conn, branch_id)
            self._assert_can_deactivate(conn, branch, branch_id)
            archived = (
                conn.execute(
                    text(
                        f"UPDATE branches SET is_active = FALSE, version_lock = version_lock + 1 "
                        f"WHERE id = :id RETURNING {_BRANCH_COLUMNS}"
                    ),
                    {"id": branch_id},
                )
                .mappings()
                .one()
            )
            return self._serialize_branch(archived)

    def get_default_branch_id(self, ctx: CompanyContext) -> UUID:
        with company_session(ctx) as conn:
            row = conn.execute(
                text(
                    "SELECT id FROM branches "
                    "WHERE is_active = TRUE "
                    "ORDER BY is_headquarters DESC, created_at ASC LIMIT 1"
                )
            ).first()
            if not row:
                raise ValidationError("Company has no active branches configured")
            return UUID(str(row[0]))
