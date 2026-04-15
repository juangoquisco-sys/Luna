from __future__ import annotations

from domain.enums import STAGE_PLAN_EXTRACT
from workers.common.runtime import run_worker


def main() -> int:
    return run_worker("luna_worker_plan_extract", STAGE_PLAN_EXTRACT)


if __name__ == "__main__":
    raise SystemExit(main())
