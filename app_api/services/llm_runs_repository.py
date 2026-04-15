from __future__ import annotations

from uuid import UUID

from app_api.core.db import get_db_connection


def create_llm_run(
    job_id: UUID | str,
    stage_name: str,
    provider: str,
    model_name: str,
    prompt_version: str | None = None,
    input_tokens: int | None = None,
    output_tokens: int | None = None,
    latency_ms: int | None = None,
    status: str = "completed",
) -> dict:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO analysis_llm_runs (
                    job_id,
                    stage_name,
                    provider,
                    model_name,
                    prompt_version,
                    input_tokens,
                    output_tokens,
                    latency_ms,
                    status
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING
                    id,
                    job_id,
                    stage_name,
                    provider,
                    model_name,
                    prompt_version,
                    input_tokens,
                    output_tokens,
                    latency_ms,
                    status,
                    created_at;
                """,
                (
                    str(job_id),
                    stage_name,
                    provider,
                    model_name,
                    prompt_version,
                    input_tokens,
                    output_tokens,
                    latency_ms,
                    status,
                ),
            )
            row = cur.fetchone()
        conn.commit()
    return row


def list_llm_runs(job_id: UUID | str, stage_name: str | None = None) -> list[dict]:
    params: list[object] = [str(job_id)]
    where_sql = "WHERE job_id = %s"
    if stage_name:
        where_sql += " AND stage_name = %s"
        params.append(stage_name)
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT
                    id,
                    job_id,
                    stage_name,
                    provider,
                    model_name,
                    prompt_version,
                    input_tokens,
                    output_tokens,
                    latency_ms,
                    status,
                    created_at
                FROM analysis_llm_runs
                {where_sql}
                ORDER BY created_at DESC, id DESC;
                """,
                params,
            )
            rows = cur.fetchall()
    return rows
