from __future__ import annotations

from domain.enums import STAGE_MEMORY_REVIEW
from workers.common.runtime import run_worker


def main() -> int:
    return run_worker("luna_worker_memory_review", STAGE_MEMORY_REVIEW)


if __name__ == "__main__":
    raise SystemExit(main())
