from __future__ import annotations

import json

from app.shared_kernel.infrastructure.db.migrations import run_all_migrations


def main() -> None:
    """Kubernetes pre-deploy migration Job entrypoint."""
    result = run_all_migrations()
    print(json.dumps(result, indent=2), flush=True)


if __name__ == "__main__":
    main()
