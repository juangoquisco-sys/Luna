from __future__ import annotations

from psycopg.types.json import Json

from app_api.core.db import get_db_connection


def _json_param(payload: object | None) -> Json:
    return Json(payload if payload is not None else {})


def upsert_artifact(
    job_id: str,
    block_id: int,
    stage_name: str,
    artifact_type: str,
    path: str,
    *,
    mime_type: str | None = None,
    checksum: str | None = None,
    size_bytes: int = 0,
    meta_json: dict | None = None,
) -> dict | None:
    if not path:
        return None
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id
                FROM analysis_artifacts
                WHERE job_id = %s AND stage_name = %s AND artifact_type = %s AND path = %s
                LIMIT 1;
                """,
                (str(job_id), stage_name, artifact_type, path),
            )
            existing = cur.fetchone()
            if existing:
                cur.execute(
                    """
                    UPDATE analysis_artifacts
                    SET mime_type = %s,
                        checksum = %s,
                        size_bytes = %s,
                        meta_json = %s
                    WHERE id = %s
                    RETURNING id, job_id, block_id, stage_name, artifact_type, path, mime_type, checksum, size_bytes, meta_json, created_at;
                    """,
                    (mime_type, checksum, size_bytes, _json_param(meta_json), existing["id"]),
                )
                row = cur.fetchone()
            else:
                cur.execute(
                    """
                    INSERT INTO analysis_artifacts (
                        job_id,
                        block_id,
                        stage_name,
                        artifact_type,
                        path,
                        mime_type,
                        checksum,
                        size_bytes,
                        meta_json
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    RETURNING id, job_id, block_id, stage_name, artifact_type, path, mime_type, checksum, size_bytes, meta_json, created_at;
                    """,
                    (str(job_id), block_id, stage_name, artifact_type, path, mime_type, checksum, size_bytes, _json_param(meta_json)),
                )
                row = cur.fetchone()
        conn.commit()
    return row


def list_job_artifacts(job_id: str, artifact_type: str | None = None) -> list[dict]:
    params: list[object] = [str(job_id)]
    where_sql = "WHERE job_id = %s"
    if artifact_type:
        where_sql += " AND artifact_type = %s"
        params.append(artifact_type)
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT id, job_id, block_id, stage_name, artifact_type, path, mime_type, checksum, size_bytes, meta_json, created_at
                FROM analysis_artifacts
                {where_sql}
                ORDER BY created_at DESC, id DESC;
                """,
                params,
            )
            rows = cur.fetchall()
    return rows
