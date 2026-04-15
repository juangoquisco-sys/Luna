from __future__ import annotations

from app_api.core.db import get_db_connection


def create_training_example(
    source_job_id,
    stage_name: str,
    input_text: str,
    retrieved_context: str | None = None,
    model_output: str | None = None,
    corrected_output: str | None = None,
    label_quality: str = "unreviewed",
    approved_for_training: bool = False,
) -> dict:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO training_examples (
                    source_job_id,
                    stage_name,
                    input_text,
                    retrieved_context,
                    model_output,
                    corrected_output,
                    label_quality,
                    approved_for_training
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id, source_job_id, stage_name, label_quality, approved_for_training, created_at;
                """,
                (
                    str(source_job_id),
                    stage_name,
                    input_text,
                    retrieved_context,
                    model_output,
                    corrected_output,
                    label_quality,
                    approved_for_training,
                ),
            )
            row = cur.fetchone()
        conn.commit()
    return row


def list_training_examples(stage_name: str | None = None) -> list[dict]:
    params: list[object] = []
    where_sql = ""
    if stage_name:
        where_sql = "WHERE stage_name = %s"
        params.append(stage_name)
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT id, source_job_id, stage_name, label_quality, approved_for_training, created_at
                FROM training_examples
                {where_sql}
                ORDER BY created_at DESC, id DESC;
                """,
                params,
            )
            rows = cur.fetchall()
    return rows


def list_training_datasets() -> list[dict]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    stage_name,
                    COUNT(*) AS examples_count,
                    COUNT(*) FILTER (WHERE approved_for_training) AS approved_count
                FROM training_examples
                GROUP BY stage_name
                ORDER BY stage_name;
                """
            )
            rows = cur.fetchall()
    return rows
