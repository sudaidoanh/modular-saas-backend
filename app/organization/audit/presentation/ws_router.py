from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.organization.audit.application.service import AuditApplicationService
from app.shared_kernel.domain.exceptions import AuthenticationError, AuthorizationError
from app.shared_kernel.infrastructure.realtime.ws_hub import notification_hub

router = APIRouter(tags=["realtime"])


def _extract_ws_token(websocket: WebSocket) -> str | None:
    query_token = websocket.query_params.get("token")
    if query_token and query_token.strip():
        return query_token.strip()
    auth_header = websocket.headers.get("authorization")
    if auth_header and auth_header.lower().startswith("bearer "):
        return auth_header.split(" ", 1)[1].strip()
    return None


def _parse_iso_expiry(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


@router.websocket("/api/ws/tenant/{company_slug}")
async def tenant_notifications_ws(websocket: WebSocket, company_slug: str) -> None:
    token = _extract_ws_token(websocket)
    try:
        principal = await asyncio.to_thread(
            AuditApplicationService().authenticate_tenant_ws, token, company_slug
        )
    except AuthenticationError:
        await websocket.close(code=4401, reason="Unauthorized")
        return
    except AuthorizationError:
        await websocket.close(code=4403, reason="Forbidden: tenant isolation enforced")
        return

    norm_slug = company_slug.strip().lower()
    channel = f"tenant:{norm_slug}"
    user_id = str(principal.user_id)
    claim = principal.memberships.get(norm_slug)
    role_str = claim.role.value if claim is not None else None
    expires_at = _parse_iso_expiry(claim.expires_at if claim is not None else None)
    if expires_at is not None and expires_at <= datetime.now(UTC):
        await websocket.close(code=4401, reason="Session expired")
        return

    await websocket.accept()
    await notification_hub.register(
        channel,
        websocket,
        user_id=user_id,
        role=role_str,
        expires_at=expires_at,
    )
    try:
        await websocket.send_json(
            {
                "type": "connected",
                "channel": channel,
                "unread_count": notification_hub.unread_count(
                    channel, user_id=user_id, role=role_str
                ),
                "notifications": notification_hub.list_notifications(
                    channel, limit=30, user_id=user_id, role=role_str
                ),
            }
        )
        while True:
            raw_text = await websocket.receive_text()
            current_expiry = notification_hub.get_connection_expiry(channel, websocket)
            effective_expiry = current_expiry if current_expiry is not None else expires_at
            if effective_expiry is not None and effective_expiry <= datetime.now(UTC):
                await websocket.close(code=4401, reason="Session expired")
                break
            try:
                msg = json.loads(raw_text)
            except json.JSONDecodeError:
                continue
            if isinstance(msg, dict) and msg.get("type") == "ping":
                await websocket.send_json({"type": "pong"})
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        await notification_hub.unregister(channel, websocket)
