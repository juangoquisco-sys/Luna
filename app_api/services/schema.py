from __future__ import annotations

import psycopg

from app_api.core.db import get_db_connection
from app_api.core.settings import get_settings


def _ensure_base_tables(conn) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS proyectos (
                id SERIAL PRIMARY KEY,
                nombre TEXT NOT NULL UNIQUE,
                archivo_word TEXT NULL,
                archivo_pdf TEXT NULL,
                created_at TIMESTAMP DEFAULT now()
            );
            """
        )


def apply_platform_schema() -> dict[str, object]:
    settings = get_settings()
    sql_text = settings.schema_path.read_text(encoding="utf-8")
    try:
        with get_db_connection() as conn:
            _ensure_base_tables(conn)
            with conn.cursor() as cur:
                for statement in [part.strip() for part in sql_text.split(";") if part.strip()]:
                    cur.execute(statement)
            conn.commit()
    except psycopg.OperationalError as exc:
        raise RuntimeError(
            f"No se pudo conectar a PostgreSQL en {settings.db_host}:{settings.db_port}. "
            "Inicia la base de datos o ajusta DB_HOST/DB_PORT."
        ) from exc
    return {"status": "ok", "schema_path": str(settings.schema_path)}
