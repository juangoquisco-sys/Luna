from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import psycopg
from dotenv import load_dotenv


PROJECT_DIR = Path(__file__).resolve().parent
REPO_DIR = PROJECT_DIR.parent
sys.path.insert(0, str(REPO_DIR))

from luna.monitoring import ingest_network_source, load_network_sources


def load_environment():
    load_dotenv(PROJECT_DIR / ".env")
    load_dotenv(PROJECT_DIR / "app" / ".env")


def get_conn():
    return psycopg.connect(
        host=os.getenv("DB_HOST", "localhost"),
        port=os.getenv("DB_PORT", "5432"),
        dbname=os.getenv("DB_NAME", "ingenieria_db"),
        user=os.getenv("DB_USER", "postgres"),
        password=os.getenv("DB_PASSWORD", "postgres"),
    )


def parse_source_ids(raw_value: str) -> set[int]:
    source_ids = set()
    for raw_part in str(raw_value or "").replace(";", ",").split(","):
        raw_part = raw_part.strip()
        if not raw_part:
            continue
        source_ids.add(int(raw_part))
    return source_ids


def update_sources_to_unlimited_depth(conn, source_ids: set[int]):
    with conn.cursor() as cur:
        if source_ids:
            for source_id in source_ids:
                cur.execute(
                    "UPDATE network_sources SET max_depth = 999 WHERE id = %s AND activo = TRUE;",
                    (source_id,),
                )
        else:
            cur.execute("UPDATE network_sources SET max_depth = 999 WHERE activo = TRUE;")
    conn.commit()


def build_parser():
    parser = argparse.ArgumentParser(description="Escanea fuentes de red LUNA.")
    parser.add_argument(
        "--source-ids",
        default="",
        help="Lista de ids separados por coma. Si se omite, escanea todas las fuentes activas.",
    )
    parser.add_argument(
        "--unlimited",
        action="store_true",
        help="Antes de escanear, fija la profundidad de las fuentes en sin limite.",
    )
    return parser


def main():
    args = build_parser().parse_args()
    load_environment()
    source_ids = parse_source_ids(args.source_ids)

    if args.unlimited:
        with get_conn() as conn:
            update_sources_to_unlimited_depth(conn, source_ids)

    with get_conn() as conn:
        sources = [source for source in load_network_sources(conn) if source["activo"]]
    if source_ids:
        sources = [source for source in sources if int(source["id"]) in source_ids]

    if not sources:
        raise SystemExit("No hay fuentes activas para escanear.")

    with get_conn() as conn:
        for source in sources:
            result = ingest_network_source(conn, source["id"])
            print(
                f"[luna_network_ingest] {source['nombre']}: "
                f"{result['documents_found']} archivos, "
                f"{result['inserted']} nuevos, "
                f"{result['updated']} actualizados, "
                f"{result['missing']} faltantes."
            )


if __name__ == "__main__":
    main()
