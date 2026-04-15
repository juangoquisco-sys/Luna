from __future__ import annotations

import os
import sys
import time

from app_api.services.orchestrator import dispatch_pending_jobs


def main() -> int:
    interval_seconds = max(3, int(os.getenv("LUNA_ORCHESTRATOR_INTERVAL_SEC", "8")))
    batch_size = max(1, int(os.getenv("LUNA_ORCHESTRATOR_BATCH_SIZE", "25")))
    sys.stdout.write(
        f"luna_orchestrator ready interval={interval_seconds}s batch={batch_size}\n"
    )
    sys.stdout.flush()

    while True:
        try:
            stats = dispatch_pending_jobs(limit=batch_size, trigger="orchestrator-loop")
            sys.stdout.write(
                "luna_orchestrator sweep "
                f"jobs={stats['jobs_scanned']} stages={stats['stages_enqueued']}\n"
            )
            sys.stdout.flush()
        except Exception as exc:
            sys.stdout.write(f"luna_orchestrator error: {exc}\n")
            sys.stdout.flush()
        time.sleep(interval_seconds)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
