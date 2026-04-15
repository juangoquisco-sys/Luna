from __future__ import annotations

from domain.enums import STAGE_QUALITY_GATE
from workers.common.runtime import run_worker


def main() -> int:
    return run_worker("luna_worker_quality", STAGE_QUALITY_GATE)


if __name__ == "__main__":
    raise SystemExit(main())
