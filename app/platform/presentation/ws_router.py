from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.platform.application.service import PlatformApplicationService
from app.shared_kernel.domain.constants import Role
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


@router.websocket("/api/ws/platform")
async def platform_notifications_ws(websocket: WebSocket) -> None:
    token = _extract_ws_token(websocket)
    try:
        principal = await asyncio.to_thread(
            PlatformApplicationService().authenticate_ws_principal, token
        )
    except AuthenticationError:
        await websocket.close(code=4401, reason="Unauthorized")
        return
    except AuthorizationError:
        await websocket.close(code=4403, reason="Forbidden: platform realm required")
        return

    channel = "platform"
    user_id = str(principal.user_id)
    role_str = Role.PLATFORM_ADMIN.value
    await websocket.accept()
    await notification_hub.register(channel, websocket, user_id=user_id, role=role_str)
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
