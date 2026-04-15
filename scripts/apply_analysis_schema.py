from __future__ import annotations

import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app_api.services.schema import apply_platform_schema


def main() -> None:
    try:
        result = apply_platform_schema()
    except RuntimeError as exc:
        print(str(exc))
        raise SystemExit(1) from exc
    print(f"Schema aplicado: {result['schema_path']}")


if __name__ == "__main__":
    main()
