from __future__ import annotations

import json
import sys
from datetime import datetime
from typing import Any

from app.platform.billing.wiring import build_anniversary_billing_service
from app.shared_kernel.domain.ports import MailPort


def run_anniversary_billing_cycle(
    as_of: datetime | None = None,
    mail: MailPort | None = None,
) -> list[dict[str, Any]]:
    """Run anniversary monthly billing across all due active companies via msb_owner."""
    return build_anniversary_billing_service().run_cycle(
        as_of=as_of,
        mail=mail,
        use_default_mail=False,
    )


def main() -> None:
    """Kubernetes anniversary billing CronJob entrypoint."""
    as_of_arg = datetime.fromisoformat(sys.argv[1]) if len(sys.argv) > 1 else None
    invoices = build_anniversary_billing_service().run_cycle(
        as_of=as_of_arg,
        use_default_mail=True,
    )
    print(json.dumps({"issued_count": len(invoices), "invoices": invoices}, indent=2), flush=True)


if __name__ == "__main__":
    main()
