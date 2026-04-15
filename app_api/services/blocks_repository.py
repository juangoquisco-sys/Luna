from __future__ import annotations

from app_api.core.db import get_db_connection


def _normalize_block(row: dict | None) -> dict | None:
    if not row:
        return None
    return {
        "id": row["id"],
        "project_id": row["project_id"],
        "name": row["name"],
        "status": row["status"],
        "active_job_id": row.get("active_job_id"),
        "created_by": row.get("created_by"),
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at"),
        "memory_files": row.get("memory_files", 0) or 0,
        "plan_files": row.get("plan_files", 0) or 0,
        "latest_job_status": row.get("latest_job_status"),
    }


def create_block(project_id: int, name: str, created_by: str | None = None) -> dict:
    name = name.strip()
    if not name:
        raise ValueError("El nombre del bloque es obligatorio.")
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id FROM proyectos WHERE id = %s;", (project_id,))
            if not cur.fetchone():
                raise ValueError(f"Proyecto {project_id} no existe.")
            cur.execute(
                """
                SELECT id, project_id, name, status, active_job_id, created_by, created_at, updated_at
                FROM analysis_blocks
                WHERE project_id = %s AND lower(name) = lower(%s);
                """,
                (project_id, name),
            )
            existing = cur.fetchone()
            if existing:
                block = existing
            else:
                cur.execute(
                    """
                    INSERT INTO analysis_blocks (project_id, name, status, created_by)
                    VALUES (%s, %s, 'draft', %s)
                    RETURNING id, project_id, name, status, active_job_id, created_by, created_at, updated_at;
                    """,
                    (project_id, name, created_by),
                )
                block = cur.fetchone()
        conn.commit()
    return _normalize_block(block)


def list_blocks(project_id: int) -> list[dict]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    b.id,
                    b.project_id,
                    b.name,
                    b.status,
                    b.active_job_id,
                    b.created_by,
                    b.created_at,
                    b.updated_at,
                    COUNT(f.id) FILTER (WHERE f.file_kind = 'memory') AS memory_files,
                    COUNT(f.id) FILTER (WHERE f.file_kind = 'plan') AS plan_files,
                    latest_job.status AS latest_job_status
                FROM analysis_blocks b
                LEFT JOIN analysis_files f ON f.block_id = b.id
                LEFT JOIN LATERAL (
                    SELECT j.status
                    FROM analysis_jobs j
                    WHERE j.block_id = b.id
                    ORDER BY j.created_at DESC
                    LIMIT 1
                ) AS latest_job ON TRUE
                WHERE b.project_id = %s
                GROUP BY
                    b.id,
                    b.project_id,
                    b.name,
                    b.status,
                    b.active_job_id,
                    b.created_by,
                    b.created_at,
                    b.updated_at,
                    latest_job.status
                ORDER BY b.created_at DESC, b.id DESC;
                """,
                (project_id,),
            )
            rows = cur.fetchall()
    return [_normalize_block(row) for row in rows]


def get_block(block_id: int) -> dict | None:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    b.id,
                    b.project_id,
                    b.name,
                    b.status,
                    b.active_job_id,
                    b.created_by,
                    b.created_at,
                    b.updated_at,
                    COUNT(f.id) FILTER (WHERE f.file_kind = 'memory') AS memory_files,
                    COUNT(f.id) FILTER (WHERE f.file_kind = 'plan') AS plan_files
                FROM analysis_blocks b
                LEFT JOIN analysis_files f ON f.block_id = b.id
                WHERE b.id = %s
                GROUP BY b.id, b.project_id, b.name, b.status, b.active_job_id, b.created_by, b.created_at, b.updated_at;
                """,
                (block_id,),
            )
            row = cur.fetchone()
    return _normalize_block(row)
