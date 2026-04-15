from __future__ import annotations

import json
import sys

from .web_app import ejecutar_pipeline


def main() -> int:
    if len(sys.argv) not in (5, 6, 7):
        print(
            "Uso: python -m luna.background_worker "
            "<job_id> <nombre> <rutas_planos_json> <rutas_memorias_json> [modelo] [rapido]"
        )
        return 2

    job_id = sys.argv[1]
    nombre = sys.argv[2]
    rutas_planos = json.loads(sys.argv[3])
    rutas_memorias = json.loads(sys.argv[4])
    modelo = sys.argv[5] if len(sys.argv) >= 6 else None
    modo_rapido = sys.argv[6].lower() in ("1", "true", "rapido") if len(sys.argv) == 7 else False
    ejecutar_pipeline(job_id, nombre, rutas_planos, rutas_memorias, modelo=modelo, modo_rapido=modo_rapido)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
