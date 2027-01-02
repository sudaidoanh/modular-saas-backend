from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from app.organization.audit.public import record_audit_event
from app.organization.maintenance.domain.ports import MaintenanceRepositoryPort
from app.organization.maintenance.domain.rules import (
    validate_maintenance_ttl_days,
    validate_maintenance_ttl_hours,
    validate_readonly_module_scope,
)
from app.shared_kernel.domain.constants import DEFAULT_TECH_TTL_DAYS, Permission
from app.shared_kernel.domain.exceptions import AuthorizationError
from app.shared_kernel.domain.ports import NotificationHubPort
from app.shared_kernel.domain.value_objects import AuthPrincipal, CompanyContext


class MaintenanceApplicationService:
    def __init__(
        self,
        repo: MaintenanceRepositoryPort,
        *,
        notifications: NotificationHubPort,
    ) -> None:
        self._repo = repo
        self._notifications = notifications

    @staticmethod
    def _actor_role_str(principal: AuthPrincipal, ctx: CompanyContext) -> str:
        role = principal.role_for_company(ctx.slug)
        return role.value if role else ""

    def list_technicians(self, ctx: CompanyContext) -> list[dict[str, Any]]:
        return self._repo.list_technicians(ctx)

    def create_technician(
        self,
        ctx: CompanyContext,
        principal: AuthPrincipal,
        *,
        email: str,
        full_name: str,
        password: str,
        ttl_days: int = DEFAULT_TECH_TTL_DAYS,
        notes: str = "",
    ) -> dict[str, Any]:
        valid_ttl = validate_maintenance_ttl_days(ttl_days)
        tech = self._repo.create_technician(
            ctx,
            email=email,
            full_name=full_name,
            password=password,
            ttl_days=valid_ttl,
            notes=notes,
        )
        record_audit_event(
            ctx,
            actor_email=principal.email,
            actor_role=self._actor_role_str(principal, ctx),
            action="maintenance.tech_created",
            resource_type="maintenance_technician",
            resource_id=str(tech["user_id"]),
            metadata={
                "email": tech["email"],
                "ttl_days": ttl_days,
                "expires_at": tech["expires_at"],
            },
        )
        self._notifications.publish_tenant(
            ctx.slug,
            "maintenance.tech_created",
            "Maintenance Technician Provisioned",
            f"Temporary technician {tech['email']} granted {ttl_days}-day access.",
            severity="info",
            metadata={"user_id": tech["user_id"], "expires_at": tech["expires_at"]},
        )
        return tech

    def update_technician_expiry(
        self,
        ctx: CompanyContext,
        principal: AuthPrincipal,
        target_user_id: UUID,
        *,
        ttl_days: int,
    ) -> dict[str, Any]:
        valid_ttl = validate_maintenance_ttl_days(ttl_days)
        tech = self._repo.update_technician_expiry(ctx, target_user_id, valid_ttl)
        exp_raw = tech.get("expires_at")
        if tech.get("is_expired") or tech.get("is_revoked"):
            self._notifications.evict_user(str(target_user_id))
        elif isinstance(exp_raw, str):
            try:
                exp_dt = datetime.fromisoformat(exp_raw)
                if exp_dt.tzinfo is None:
                    exp_dt = exp_dt.replace(tzinfo=UTC)
                if exp_dt <= datetime.now(UTC):
                    self._notifications.evict_user(str(target_user_id))
                else:
                    self._notifications.update_user_expiry(str(target_user_id), exp_dt)
            except ValueError:
                pass
        record_audit_event(
            ctx,
            actor_email=principal.email,
            actor_role=self._actor_role_str(principal, ctx),
            action="maintenance.tech_expiry_updated",
            resource_type="maintenance_technician",
            resource_id=str(target_user_id),
            metadata={"ttl_days": ttl_days, "expires_at": tech["expires_at"]},
        )
        return tech

    def revoke_technician(
        self,
        ctx: CompanyContext,
        principal: AuthPrincipal,
        target_user_id: UUID,
    ) -> dict[str, Any]:
        tech = self._repo.revoke_technician(ctx, target_user_id)
        self._notifications.evict_user(str(target_user_id))
        record_audit_event(
            ctx,
            actor_email=principal.email,
            actor_role=self._actor_role_str(principal, ctx),
            action="maintenance.tech_revoked",
            resource_type="maintenance_technician",
            resource_id=str(target_user_id),
            metadata={"email": tech["email"]},
        )
        self._notifications.publish_tenant(
            ctx.slug,
            "maintenance.tech_revoked",
            "Maintenance Technician Revoked",
            f"Access immediately revoked for technician {tech['email']}.",
            severity="warning",
            metadata={"user_id": tech["user_id"]},
        )
        return tech

    def list_requests(
        self,
        ctx: CompanyContext,
        principal: AuthPrincipal,
        *,
        status: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        can_manage = principal.can(ctx.slug, Permission.MAINTENANCE_MANAGE)
        tech_filter = None if can_manage else principal.user_id
        return self._repo.list_requests(
            ctx,
            technician_user_id=tech_filter,
            status=status,
            page=page,
            page_size=page_size,
        )

    def create_access_request(
        self,
        ctx: CompanyContext,
        principal: AuthPrincipal,
        *,
        module_code: str,
        reason: str,
        requested_duration_hours: int = 24,
    ) -> dict[str, Any]:
        norm_module = validate_readonly_module_scope(module_code)
        valid_hours = validate_maintenance_ttl_hours(
            requested_duration_hours, field_name="requested_duration_hours"
        )
        req = self._repo.create_access_request(
            ctx,
            principal=principal,
            module_code=norm_module,
            reason=reason,
            requested_duration_hours=valid_hours,
        )
        record_audit_event(
            ctx,
            actor_email=principal.email,
            actor_role=self._actor_role_str(principal, ctx),
            action="maintenance.access_requested",
            resource_type="maintenance_access_request",
            resource_id=str(req["id"]),
            metadata={
                "module_code": req["module_code"],
                "requested_duration_hours": req["requested_duration_hours"],
            },
        )
        self._notifications.publish_tenant(
            ctx.slug,
            "maintenance.access_requested",
            "Maintenance Trace Request",
            (
                f"{principal.email} requested read-only trace access to module "
                f"'{req['module_code']}' ({req['requested_duration_hours']}h)."
            ),
            severity="info",
            metadata={
                "request_id": req["id"],
                "module_code": req["module_code"],
                "technician_email": principal.email,
            },
        )
        return req

    def approve_access_request(
        self,
        ctx: CompanyContext,
        principal: AuthPrincipal,
        request_id: UUID,
        *,
        duration_hours: int | None = None,
        review_note: str = "",
    ) -> dict[str, Any]:
        valid_duration = (
            validate_maintenance_ttl_hours(duration_hours, field_name="duration_hours")
            if duration_hours is not None
            else None
        )
        req = self._repo.review_access_request(
            ctx,
            request_id,
            approve=True,
            reviewer_email=principal.email,
            duration_hours=valid_duration,
            review_note=review_note,
        )
        record_audit_event(
            ctx,
            actor_email=principal.email,
            actor_role=self._actor_role_str(principal, ctx),
            action="maintenance.request_approved",
            resource_type="maintenance_access_request",
            resource_id=str(request_id),
            metadata={
                "module_code": req["module_code"],
                "technician_email": req["technician_email"],
                "expires_at": req["expires_at"],
            },
        )
        self._notifications.publish_tenant(
            ctx.slug,
            "maintenance.access_approved",
            "Maintenance Trace Approved",
            (
                f"Approved read-only trace access for {req['technician_email']} "
                f"on module '{req['module_code']}'."
            ),
            severity="success",
            metadata={
                "request_id": req["id"],
                "module_code": req["module_code"],
                "expires_at": req["expires_at"],
            },
        )
        return req

    def reject_access_request(
        self,
        ctx: CompanyContext,
        principal: AuthPrincipal,
        request_id: UUID,
        *,
        review_note: str = "",
    ) -> dict[str, Any]:
        req = self._repo.review_access_request(
            ctx,
            request_id,
            approve=False,
            reviewer_email=principal.email,
            review_note=review_note,
        )
        record_audit_event(
            ctx,
            actor_email=principal.email,
            actor_role=self._actor_role_str(principal, ctx),
            action="maintenance.request_rejected",
            resource_type="maintenance_access_request",
            resource_id=str(request_id),
            metadata={
                "module_code": req["module_code"],
                "technician_email": req["technician_email"],
                "review_note": req["review_note"],
            },
        )
        self._notifications.publish_tenant(
            ctx.slug,
            "maintenance.access_rejected",
            "Maintenance Trace Rejected",
            (
                f"Rejected trace request from {req['technician_email']} "
                f"for module '{req['module_code']}'."
            ),
            severity="warning",
            metadata={"request_id": req["id"], "module_code": req["module_code"]},
        )
        return req

    def revoke_access_request(
        self,
        ctx: CompanyContext,
        principal: AuthPrincipal,
        request_id: UUID,
        *,
        review_note: str = "",
    ) -> dict[str, Any]:
        req = self._repo.revoke_access_request(
            ctx,
            request_id,
            reviewer_email=principal.email,
            review_note=review_note,
        )
        record_audit_event(
            ctx,
            actor_email=principal.email,
            actor_role=self._actor_role_str(principal, ctx),
            action="maintenance.request_revoked",
            resource_type="maintenance_access_request",
            resource_id=str(request_id),
            metadata={
                "module_code": req["module_code"],
                "technician_email": req["technician_email"],
            },
        )
        self._notifications.publish_tenant(
            ctx.slug,
            "maintenance.access_revoked",
            "Maintenance Trace Grant Revoked",
            (
                f"Revoked trace grant for {req['technician_email']} "
                f"on module '{req['module_code']}'."
            ),
            severity="warning",
            metadata={"request_id": req["id"], "module_code": req["module_code"]},
        )
        return req

    def _require_trace_grant(
        self, ctx: CompanyContext, principal: AuthPrincipal, module_code: str
    ) -> dict[str, Any] | None:
        if principal.can(ctx.slug, Permission.MAINTENANCE_MANAGE):
            return None
        grant = self._repo.has_active_grant(ctx, principal.user_id, module_code)
        if grant is None:
            raise AuthorizationError(
                f"Forbidden: no active approved maintenance grant for module '{module_code}'"
            )
        return grant

    def trace_module_data(
        self,
        ctx: CompanyContext,
        principal: AuthPrincipal,
        module_code: str,
        *,
        limit: int = 50,
    ) -> dict[str, Any]:
        norm_module = validate_readonly_module_scope(module_code)
        grant = self._require_trace_grant(ctx, principal, norm_module)
        payload = self._repo.read_module_trace_data(ctx, norm_module, limit=limit)
        record_audit_event(
            ctx,
            actor_email=principal.email,
            actor_role=self._actor_role_str(principal, ctx),
            action="maintenance.trace_read",
            resource_type="maintenance_trace",
            resource_id=payload["module_code"],
            metadata={
                "trace_kind": "data",
                "module_code": payload["module_code"],
                "table_count": len(payload["tables"]),
                "grant_id": grant["id"] if grant else None,
            },
        )
        if grant is not None:
            payload["grant_expires_at"] = grant["expires_at"]
        return payload

    def trace_module_logs(
        self,
        ctx: CompanyContext,
        principal: AuthPrincipal,
        module_code: str,
        *,
        limit: int = 50,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        norm_module = validate_readonly_module_scope(module_code)
        grant = self._require_trace_grant(ctx, principal, norm_module)
        payload = self._repo.read_module_trace_logs(
            ctx, norm_module, limit=limit, request_id=request_id
        )
        record_audit_event(
            ctx,
            actor_email=principal.email,
            actor_role=self._actor_role_str(principal, ctx),
            action="maintenance.trace_read",
            resource_type="maintenance_trace",
            resource_id=payload["module_code"],
            metadata={
                "trace_kind": "logs",
                "module_code": payload["module_code"],
                "audit_count": len(payload["audit_logs"]),
                "outbox_count": len(payload["outbox_events"]),
                "grant_id": grant["id"] if grant else None,
            },
        )
        if grant is not None:
            payload["grant_expires_at"] = grant["expires_at"]
        return payload
