from __future__ import annotations

from app_api.core.db import get_db_connection


def register_file(
    block_id: int,
    file_kind: str,
    original_name: str,
    stored_path: str,
    mime_type: str | None = None,
    checksum: str | None = None,
    size_bytes: int = 0,
) -> dict:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO analysis_files (
                    block_id,
                    file_kind,
                    original_name,
                    stored_path,
                    mime_type,
                    checksum,
                    size_bytes
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                RETURNING id, block_id, file_kind, original_name, stored_path, mime_type, checksum, size_bytes, created_at;
                """,
                (block_id, file_kind, original_name, stored_path, mime_type, checksum, size_bytes),
            )
            row = cur.fetchone()
        conn.commit()
    return row


def list_block_files(block_id: int) -> list[dict]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, block_id, file_kind, original_name, stored_path, mime_type, checksum, size_bytes, created_at
                FROM analysis_files
                WHERE block_id = %s
                ORDER BY created_at DESC, id DESC;
                """,
                (block_id,),
            )
            rows = cur.fetchall()
    return rows
