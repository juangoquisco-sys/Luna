from __future__ import annotations

from app_api.core.db import get_db_connection


def create_document(
    title: str,
    doc_type: str,
    source_type: str,
    source_path: str,
    project_id: int | None = None,
    block_id: int | None = None,
    approved: bool = False,
    version_label: str | None = None,
) -> dict:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO knowledge_documents (
                    project_id,
                    block_id,
                    title,
                    doc_type,
                    source_type,
                    source_path,
                    approved,
                    version_label
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING
                    id,
                    project_id,
                    block_id,
                    title,
                    doc_type,
                    source_type,
                    source_path,
                    approved,
                    version_label,
                    created_at;
                """,
                (project_id, block_id, title, doc_type, source_type, source_path, approved, version_label),
            )
            row = cur.fetchone()
        conn.commit()
    return row


def list_documents(project_id: int | None = None, block_id: int | None = None) -> list[dict]:
    conditions = []
    params: list[object] = []
    if project_id is not None:
        conditions.append("project_id = %s")
        params.append(project_id)
    if block_id is not None:
        conditions.append("block_id = %s")
        params.append(block_id)
    where_sql = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT
                    id,
                    project_id,
                    block_id,
                    title,
                    doc_type,
                    source_type,
                    source_path,
                    approved,
                    version_label,
                    created_at
                FROM knowledge_documents
                {where_sql}
                ORDER BY created_at DESC, id DESC;
                """,
                params,
            )
            rows = cur.fetchall()
    return rows
