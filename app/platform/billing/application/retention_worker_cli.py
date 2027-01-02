from __future__ import annotations

import json
import sys
from datetime import datetime
from typing import Any

from app.platform.billing.wiring import build_retention_worker_service
from app.shared_kernel.domain.ports import MailPort


def run_retention_sweep_cycle(
    as_of: datetime | None = None,
    mail: MailPort | None = None,
) -> dict[str, Any]:
    """Run 7-day pre-purge warning emails and expired module/plan purges via msb_owner."""
    return build_retention_worker_service().run_sweep(
        as_of=as_of,
        mail=mail,
        use_default_mail=False,
    )


run_retention_sweep = run_retention_sweep_cycle
run_retention_cleanup_cycle = run_retention_sweep_cycle


def main() -> None:
    """Kubernetes retention warning & purge CronJob entrypoint."""
    as_of_arg = datetime.fromisoformat(sys.argv[1]) if len(sys.argv) > 1 else None
    result = build_retention_worker_service().run_sweep(
        as_of=as_of_arg,
        use_default_mail=True,
    )
    print(json.dumps(result, indent=2), flush=True)


if __name__ == "__main__":
    main()
