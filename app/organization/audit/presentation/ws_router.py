from __future__ import annotations

import asyncio
import json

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


@router.websocket("/api/ws/tenant/{company_slug}")
async def tenant_notifications_ws(websocket: WebSocket, company_slug: str) -> None:
    token = _extract_ws_token(websocket)
    try:
        await asyncio.to_thread(
            AuditApplicationService().authenticate_tenant_ws, token, company_slug
        )
    except AuthenticationError:
        await websocket.close(code=4401, reason="Unauthorized")
        return
    except AuthorizationError:
        await websocket.close(code=4403, reason="Forbidden: tenant isolation enforced")
        return

    channel = f"tenant:{company_slug.strip().lower()}"
    await websocket.accept()
    await notification_hub.register(channel, websocket)
    try:
        await websocket.send_json(
            {
                "type": "connected",
                "channel": channel,
                "unread_count": notification_hub.unread_count(channel),
                "notifications": notification_hub.list_notifications(channel, limit=30),
            }
        )
        while True:
            raw_text = await websocket.receive_text()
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
