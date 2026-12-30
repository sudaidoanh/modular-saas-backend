from __future__ import annotations

import json
import sys
from datetime import datetime
from typing import Any

from app.platform.billing.infrastructure.owner_billing_repository import (
    SqlAlchemyOwnerBillingRepository,
)
from app.shared_kernel.domain.ports import MailPort
from app.shared_kernel.infrastructure.mail.smtp_mail import SmtpMailAdapter


def run_anniversary_billing_cycle(
    as_of: datetime | None = None,
    mail: MailPort | None = None,
) -> list[dict[str, Any]]:
    """Run anniversary monthly billing across all due active companies via msb_owner."""
    return SqlAlchemyOwnerBillingRepository().run_anniversary_billing(as_of=as_of, mail=mail)


if __name__ == "__main__":
    as_of_arg = datetime.fromisoformat(sys.argv[1]) if len(sys.argv) > 1 else None
    invoices = run_anniversary_billing_cycle(as_of=as_of_arg, mail=SmtpMailAdapter())
    print(json.dumps({"issued_count": len(invoices), "invoices": invoices}, indent=2), flush=True)
