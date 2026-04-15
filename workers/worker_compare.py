from __future__ import annotations

from domain.enums import STAGE_COMPARE_REVIEW
from workers.common.runtime import run_worker


def main() -> int:
    return run_worker("luna_worker_compare", STAGE_COMPARE_REVIEW)


if __name__ == "__main__":
    raise SystemExit(main())
