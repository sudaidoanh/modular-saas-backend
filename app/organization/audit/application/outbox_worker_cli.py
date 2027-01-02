from __future__ import annotations

import json
from typing import Any

from app.organization.audit.wiring import build_outbox_relay_service
from app.shared_kernel.domain.ports import MailPort


def run_outbox_relay_cycle(
    mail: MailPort | None = None,
    max_batch: int = 50,
    retry_backoff_seconds: int = 30,
) -> dict[str, Any]:
    """Relay pending outbox events across all active company schemas."""
    return build_outbox_relay_service(mail=mail).run_cycle(
        max_batch=max_batch,
        retry_backoff_seconds=retry_backoff_seconds,
    )


def main() -> None:
    """Kubernetes transactional outbox relay worker entrypoint."""
    result = run_outbox_relay_cycle()
    print(json.dumps(result, indent=2), flush=True)


if __name__ == "__main__":
    main()
