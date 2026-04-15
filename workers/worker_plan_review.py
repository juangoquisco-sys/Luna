from __future__ import annotations

from domain.enums import STAGE_PLAN_REVIEW
from workers.common.runtime import run_worker


def main() -> int:
    return run_worker("luna_worker_plan_review", STAGE_PLAN_REVIEW)


if __name__ == "__main__":
    raise SystemExit(main())
