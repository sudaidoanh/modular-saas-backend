from __future__ import annotations

import json
import sys
from datetime import datetime
from typing import Any

from app.platform.billing.infrastructure.owner_retention_repository import (
    SqlAlchemyOwnerRetentionRepository,
)
from app.shared_kernel.domain.ports import MailPort
from app.shared_kernel.infrastructure.mail.smtp_mail import SmtpMailAdapter


def run_retention_sweep_cycle(
    as_of: datetime | None = None,
    mail: MailPort | None = None,
) -> dict[str, Any]:
    """Run 7-day pre-purge warning emails and expired module/plan purges via msb_owner."""
    return SqlAlchemyOwnerRetentionRepository().run_retention_sweep(as_of=as_of, mail=mail)


run_retention_sweep = run_retention_sweep_cycle


if __name__ == "__main__":
    as_of_arg = datetime.fromisoformat(sys.argv[1]) if len(sys.argv) > 1 else None
    result = run_retention_sweep_cycle(as_of=as_of_arg, mail=SmtpMailAdapter())
    print(json.dumps(result, indent=2), flush=True)
