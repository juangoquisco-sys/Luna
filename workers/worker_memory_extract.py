from __future__ import annotations

from domain.enums import STAGE_MEMORY_EXTRACT
from workers.common.runtime import run_worker


def main() -> int:
    return run_worker("luna_worker_memory_extract", STAGE_MEMORY_EXTRACT)


if __name__ == "__main__":
    raise SystemExit(main())
