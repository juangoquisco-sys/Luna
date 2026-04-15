from __future__ import annotations

from app_api.core.db import get_db_connection


def _normalize_project(row: dict | None) -> dict | None:
    if not row:
        return None
    return {
        "id": row["id"],
        "name": row["nombre"],
        "created_at": row.get("created_at"),
    }


def create_project(name: str) -> dict:
    name = name.strip()
    if not name:
        raise ValueError("El nombre del proyecto es obligatorio.")
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id, nombre, created_at FROM proyectos WHERE lower(nombre) = lower(%s);", (name,))
            existing = cur.fetchone()
            if existing:
                return _normalize_project(existing)
            cur.execute(
                "INSERT INTO proyectos (nombre) VALUES (%s) RETURNING id, nombre, created_at;",
                (name,),
            )
            project = cur.fetchone()
        conn.commit()
    return _normalize_project(project)


def list_projects() -> list[dict]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id, nombre, created_at FROM proyectos ORDER BY created_at DESC, id DESC;")
            rows = cur.fetchall()
    return [_normalize_project(row) for row in rows]


def get_project(project_id: int) -> dict | None:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id, nombre, created_at FROM proyectos WHERE id = %s;", (project_id,))
            row = cur.fetchone()
    return _normalize_project(row)
