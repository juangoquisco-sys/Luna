from __future__ import annotations

from domain.enums import STAGE_FINAL_REPORT
from workers.common.runtime import run_worker


def main() -> int:
    return run_worker("luna_worker_finalize", STAGE_FINAL_REPORT)


if __name__ == "__main__":
    raise SystemExit(main())
