from __future__ import annotations

from typing import Any

from app.organization.workspace.domain.rules import sanitize_workspace_layout_payload
from app.shared_kernel.infrastructure.security.sanitizers import validate_safe_url


def validate_workspace_layout_payload(payload: dict[str, Any]) -> dict[str, Any]:
    return sanitize_workspace_layout_payload(payload, url_validator=validate_safe_url)
