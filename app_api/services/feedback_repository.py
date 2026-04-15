from __future__ import annotations

from app_api.core.db import get_db_connection


def create_feedback(job_id, stage_name: str, reviewer_user: str, accepted: bool, score: float | None, notes: str | None) -> dict:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO feedback_reviews (job_id, stage_name, reviewer_user, accepted, score, notes)
                VALUES (%s, %s, %s, %s, %s, %s)
                RETURNING id, job_id, stage_name, reviewer_user, accepted, score, notes, created_at;
                """,
                (str(job_id), stage_name, reviewer_user, accepted, score, notes),
            )
            row = cur.fetchone()
        conn.commit()
    return row


def list_feedback(job_id) -> list[dict]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, job_id, stage_name, reviewer_user, accepted, score, notes, created_at
                FROM feedback_reviews
                WHERE job_id = %s
                ORDER BY created_at DESC, id DESC;
                """,
                (str(job_id),),
            )
            rows = cur.fetchall()
    return rows
