from __future__ import annotations

from statistics import median
from datetime import datetime
from typing import cast
from uuid import UUID, uuid4

from psycopg.types.json import Json

from app_api.core.db import get_db_connection
from domain.enums import (
    JOB_STATUS_COMPLETED,
    JOB_STATUS_FAILED,
    JOB_STATUS_PENDING,
    JOB_STATUS_RUNNING,
    STAGE_STATUS_COMPLETED,
    STAGE_STATUS_FAILED,
    STAGE_STATUS_PENDING,
    STAGE_STATUS_QUEUED,
    STAGE_STATUS_RUNNING,
)
from domain.model_routing import policy_for_stage
from domain.stage_graph import build_stage_plan, stage_dependencies


JOB_FILE_REQUIREMENTS: dict[str, tuple[str, ...]] = {
    "full_review": ("memory", "plan"),
    "memory_review": ("memory",),
    "plan_review": ("plan",),
    "compare_review": ("memory", "plan"),
}


def _json_param(payload: object | None) -> Json:
    return Json(payload if payload is not None else {})


def _sort_stages(rows: list[dict]) -> list[dict]:
    order = {stage.name: index for index, stage in enumerate(build_stage_plan())}
    return sorted(rows, key=lambda row: order.get(row["stage_name"], 999))


def _attach_policy(stage_row: dict, llm_run_row: dict | None = None) -> dict:
    policy = policy_for_stage(stage_row["stage_name"])
    enriched = dict(stage_row)
    enriched["model_provider"] = str((llm_run_row or {}).get("provider") or policy.provider)
    enriched["model_name"] = str((llm_run_row or {}).get("model_name") or policy.model_name)
    return enriched


def _job_progress_from_stages(stages: list[dict]) -> int:
    progress = 0
    for stage in stages:
        if stage["status"] == STAGE_STATUS_COMPLETED:
            progress = max(progress, int(stage["progress_end"]))
            continue
        span = max(0, int(stage["progress_end"]) - int(stage["progress_start"]))
        stage_progress = max(0, min(100, int(stage["progress"])))
        absolute = int(stage["progress_start"]) + round((span * stage_progress) / 100)
        progress = max(progress, absolute)
    if stages and all(stage["status"] == STAGE_STATUS_COMPLETED for stage in stages):
        return 100
    return min(progress, 100)


def _job_status_from_stages(stages: list[dict]) -> tuple[str, str | None]:
    if any(stage["status"] == STAGE_STATUS_FAILED for stage in stages):
        current = next((stage["stage_name"] for stage in stages if stage["status"] == STAGE_STATUS_FAILED), None)
        return JOB_STATUS_FAILED, current
    running_stage = next((stage["stage_name"] for stage in stages if stage["status"] == STAGE_STATUS_RUNNING), None)
    if running_stage:
        return JOB_STATUS_RUNNING, running_stage
    if stages and all(stage["status"] == STAGE_STATUS_COMPLETED for stage in stages):
        return JOB_STATUS_COMPLETED, stages[-1]["stage_name"]
    current = next((stage["stage_name"] for stage in stages if stage["status"] != STAGE_STATUS_PENDING), None)
    return JOB_STATUS_PENDING, current


def _stage_map(stages: list[dict]) -> dict[str, dict]:
    return {stage["stage_name"]: stage for stage in stages}


def _duration_seconds(started_at: datetime | None, finished_at: datetime | None) -> int | None:
    if not started_at or not finished_at:
        return None
    return max(0, int((finished_at - started_at).total_seconds()))


def _normalize_profile_text(value: object) -> str:
    return "".join(ch.lower() for ch in str(value or "") if ch.isalnum())


def _size_bucket(size_bytes: object) -> str:
    size_value = max(0, int(size_bytes or 0))
    if size_value <= 5 * 1024 * 1024:
        return "xs"
    if size_value <= 20 * 1024 * 1024:
        return "sm"
    if size_value <= 80 * 1024 * 1024:
        return "md"
    return "lg"


def _build_profile_key(
    job_type: object,
    memory_files: object,
    plan_files: object,
    memory_size_bytes: object,
    plan_size_bytes: object,
) -> str:
    normalized_job = _normalize_profile_text(job_type)
    return (
        f"{normalized_job}"
        f"::m{int(memory_files or 0)}:{_size_bucket(memory_size_bytes)}"
        f"::p{int(plan_files or 0)}:{_size_bucket(plan_size_bytes)}"
    )


def _scope_bucket() -> dict[str, object]:
    return {
        "durations": [],
        "observations": [],
        "total": 0,
        "success": 0,
    }


def _scope_stats(bucket: dict[str, object]) -> dict[str, object]:
    durations = list(bucket["durations"])
    observations = list(bucket["observations"])
    total = int(bucket["total"])
    success = int(bucket["success"])
    return {
        "samples": total,
        "success_rate": round((success * 100) / total, 1) if total else None,
        "median_seconds": int(median(durations)) if durations else None,
        "avg_observations": round(sum(observations) / len(observations), 1) if observations else None,
    }


def _summarize_stage_baselines(raw_rows: list[dict], current_job: dict) -> list[dict]:
    current_block_id = int(current_job["block_id"])
    current_project_id = int(current_job["project_id"])
    current_profile_key = _build_profile_key(
        current_job.get("job_type"),
        current_job.get("memory_files"),
        current_job.get("plan_files"),
        current_job.get("memory_size_bytes"),
        current_job.get("plan_size_bytes"),
    )
    by_stage: dict[str, dict[str, dict[str, object]]] = {}

    for row in raw_rows:
        duration = _duration_seconds(row.get("started_at"), row.get("finished_at"))
        stage_status = str(row.get("status") or "").strip().lower()
        observations_count = row.get("observations_count")
        observations_value = int(observations_count or 0) if observations_count is not None else None
        if duration is None:
            duration = None
        stage_name = str(row["stage_name"])
        bucket = by_stage.setdefault(
            stage_name,
            {"block": _scope_bucket(), "profile": _scope_bucket(), "project": _scope_bucket()},
        )

        def _apply(scope_name: str) -> None:
            scope = bucket[scope_name]
            scope["total"] = int(scope["total"]) + 1
            if stage_status == STAGE_STATUS_COMPLETED:
                scope["success"] = int(scope["success"]) + 1
                if duration is not None:
                    cast(list, scope["durations"]).append(duration)
                if observations_value is not None:
                    cast(list, scope["observations"]).append(observations_value)

        if int(row["project_id"]) == current_project_id:
            _apply("project")
        if int(row["block_id"]) == current_block_id:
            _apply("block")
        if _build_profile_key(
            row.get("job_type"),
            row.get("memory_files"),
            row.get("plan_files"),
            row.get("memory_size_bytes"),
            row.get("plan_size_bytes"),
        ) == current_profile_key:
            _apply("profile")

    summary_rows = []
    for stage in build_stage_plan():
        bucket = by_stage.get(
            stage.name,
            {"block": _scope_bucket(), "profile": _scope_bucket(), "project": _scope_bucket()},
        )
        block_stats = _scope_stats(bucket["block"])
        profile_stats = _scope_stats(bucket["profile"])
        project_stats = _scope_stats(bucket["project"])

        block_median = block_stats["median_seconds"]
        profile_median = profile_stats["median_seconds"]
        project_median = project_stats["median_seconds"]

        selected_scope = "none"
        selected_seconds = None
        selected_success_rate = None
        selected_observations_avg = None
        selected_samples = 0
        if block_median is not None:
            selected_scope = "block"
            selected_seconds = block_median
            selected_success_rate = block_stats["success_rate"]
            selected_observations_avg = block_stats["avg_observations"]
            selected_samples = int(block_stats["samples"] or 0)
        elif profile_median is not None:
            selected_scope = "profile"
            selected_seconds = profile_median
            selected_success_rate = profile_stats["success_rate"]
            selected_observations_avg = profile_stats["avg_observations"]
            selected_samples = int(profile_stats["samples"] or 0)
        elif project_median is not None:
            selected_scope = "project"
            selected_seconds = project_median
            selected_success_rate = project_stats["success_rate"]
            selected_observations_avg = project_stats["avg_observations"]
            selected_samples = int(project_stats["samples"] or 0)

        summary_rows.append(
            {
                "stage_name": stage.name,
                "block_samples": block_stats["samples"],
                "block_median_seconds": block_median,
                "block_success_rate": block_stats["success_rate"],
                "block_avg_observations": block_stats["avg_observations"],
                "profile_samples": profile_stats["samples"],
                "profile_median_seconds": profile_median,
                "profile_success_rate": profile_stats["success_rate"],
                "profile_avg_observations": profile_stats["avg_observations"],
                "project_samples": project_stats["samples"],
                "project_median_seconds": project_median,
                "project_success_rate": project_stats["success_rate"],
                "project_avg_observations": project_stats["avg_observations"],
                "selected_scope": selected_scope,
                "selected_seconds": selected_seconds,
                "selected_success_rate": selected_success_rate,
                "selected_avg_observations": selected_observations_avg,
                "selected_samples": selected_samples,
            }
        )
    return summary_rows


def _validate_stage_transition(stages: list[dict], stage_name: str, new_status: str) -> None:
    if new_status not in {STAGE_STATUS_RUNNING, STAGE_STATUS_COMPLETED}:
        return
    by_name = _stage_map(stages)
    missing = [dep for dep in stage_dependencies(stage_name) if by_name.get(dep, {}).get("status") != STAGE_STATUS_COMPLETED]
    if missing:
        deps = ", ".join(missing)
        raise ValueError(f"La etapa {stage_name} requiere dependencias completadas: {deps}.")


def _validate_required_files(cur, block_id: int, job_type: str) -> None:
    required_kinds = JOB_FILE_REQUIREMENTS.get(job_type)
    if required_kinds is None:
        raise ValueError(f"Tipo de job no soportado: {job_type}.")
    cur.execute(
        """
        SELECT
            COUNT(*) FILTER (WHERE file_kind = 'memory') AS memory_count,
            COUNT(*) FILTER (WHERE file_kind = 'plan') AS plan_count
        FROM analysis_files
        WHERE block_id = %s;
        """,
        (block_id,),
    )
    counts = cur.fetchone() or {}
    missing = []
    if "memory" in required_kinds and not counts.get("memory_count", 0):
        missing.append("memoria")
    if "plan" in required_kinds and not counts.get("plan_count", 0):
        missing.append("plano")
    if missing:
        raise ValueError(f"Faltan archivos requeridos para {job_type}: {', '.join(missing)}.")


def _validate_no_active_job(cur, block_id: int) -> None:
    cur.execute(
        """
        SELECT id, status
        FROM analysis_jobs
        WHERE block_id = %s AND status IN (%s, %s)
        ORDER BY created_at DESC
        LIMIT 1;
        """,
        (block_id, JOB_STATUS_PENDING, JOB_STATUS_RUNNING),
    )
    row = cur.fetchone()
    if row:
        raise ValueError(f"El bloque ya tiene un job activo: {row['id']} ({row['status']}).")


def append_event(job_id: UUID | str, stage_name: str | None, level: str, message: str, payload_json: dict | None = None) -> None:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO analysis_events (job_id, stage_name, level, message, payload_json)
                VALUES (%s, %s, %s, %s, %s);
                """,
                (str(job_id), stage_name, level, message, _json_param(payload_json)),
            )
        conn.commit()


def list_jobs(project_id: int | None = None, block_id: int | None = None, limit: int = 50) -> list[dict]:
    conditions = []
    params: list[object] = []
    if project_id is not None:
        conditions.append("project_id = %s")
        params.append(project_id)
    if block_id is not None:
        conditions.append("block_id = %s")
        params.append(block_id)
    where_sql = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    params.append(limit)
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT
                    id,
                    project_id,
                    block_id,
                    requested_by,
                    job_type,
                    status,
                    current_stage,
                    progress_total,
                    error_text,
                    created_at,
                    started_at,
                    finished_at
                FROM analysis_jobs
                {where_sql}
                ORDER BY created_at DESC
                LIMIT %s;
                """,
                params,
            )
            rows = cur.fetchall()
    return rows


def get_job(job_id: UUID | str) -> dict | None:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    id,
                    project_id,
                    block_id,
                    requested_by,
                    job_type,
                    status,
                    current_stage,
                    progress_total,
                    error_text,
                    created_at,
                    started_at,
                    finished_at
                FROM analysis_jobs
                WHERE id = %s;
                """,
                (str(job_id),),
            )
            row = cur.fetchone()
    return row


def list_job_stages(job_id: UUID | str) -> list[dict]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    id,
                    job_id,
                    stage_name,
                    status,
                    progress,
                    progress_start,
                    progress_end,
                    queue_name,
                    worker_name,
                    retry_count,
                    log_text,
                    started_at,
                    finished_at
                FROM analysis_job_stages
                WHERE job_id = %s;
                """,
                (str(job_id),),
            )
            rows = cur.fetchall()
            cur.execute(
                """
                SELECT DISTINCT ON (stage_name)
                    stage_name,
                    provider,
                    model_name
                FROM analysis_llm_runs
                WHERE job_id = %s
                ORDER BY stage_name, created_at DESC, id DESC;
                """,
                (str(job_id),),
            )
            llm_rows = {row["stage_name"]: row for row in cur.fetchall()}
    return [_attach_policy(row, llm_rows.get(row["stage_name"])) for row in _sort_stages(rows)]


def list_job_events(job_id: UUID | str) -> list[dict]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, job_id, stage_name, level, message, payload_json, created_at
                FROM analysis_events
                WHERE job_id = %s
                ORDER BY created_at DESC, id DESC;
                """,
                (str(job_id),),
            )
            rows = cur.fetchall()
    return rows


def get_job_stage_baselines(job_id: UUID | str) -> list[dict]:
    job = get_job(job_id)
    if not job:
        return []
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    COALESCE(COUNT(*) FILTER (WHERE file_kind = 'memory'), 0) AS memory_files,
                    COALESCE(SUM(size_bytes) FILTER (WHERE file_kind = 'memory'), 0) AS memory_size_bytes,
                    COALESCE(COUNT(*) FILTER (WHERE file_kind = 'plan'), 0) AS plan_files,
                    COALESCE(SUM(size_bytes) FILTER (WHERE file_kind = 'plan'), 0) AS plan_size_bytes
                FROM analysis_files
                WHERE block_id = %s;
                """,
                (int(job["block_id"]),),
            )
            current_file_profile = cur.fetchone() or {}
            current_job = dict(job)
            current_job["memory_files"] = int(current_file_profile.get("memory_files") or 0)
            current_job["memory_size_bytes"] = int(current_file_profile.get("memory_size_bytes") or 0)
            current_job["plan_files"] = int(current_file_profile.get("plan_files") or 0)
            current_job["plan_size_bytes"] = int(current_file_profile.get("plan_size_bytes") or 0)
            cur.execute(
                """
                SELECT
                    j.id AS job_id,
                    j.project_id,
                    j.block_id,
                    j.job_type,
                    fs.memory_files,
                    fs.memory_size_bytes,
                    fs.plan_files,
                    fs.plan_size_bytes,
                    s.stage_name,
                    s.status,
                    s.started_at,
                    s.finished_at,
                    COALESCE((a.meta_json->>'observations_count')::int, NULL) AS observations_count
                FROM analysis_jobs j
                JOIN (
                    SELECT
                        block_id,
                        COALESCE(COUNT(*) FILTER (WHERE file_kind = 'memory'), 0) AS memory_files,
                        COALESCE(SUM(size_bytes) FILTER (WHERE file_kind = 'memory'), 0) AS memory_size_bytes,
                        COALESCE(COUNT(*) FILTER (WHERE file_kind = 'plan'), 0) AS plan_files,
                        COALESCE(SUM(size_bytes) FILTER (WHERE file_kind = 'plan'), 0) AS plan_size_bytes
                    FROM analysis_files
                    GROUP BY block_id
                ) fs ON fs.block_id = j.block_id
                JOIN analysis_job_stages s ON s.job_id = j.id
                LEFT JOIN analysis_artifacts a
                    ON a.job_id = j.id
                   AND a.stage_name = s.stage_name
                   AND a.artifact_type = (s.stage_name || '_json')
                WHERE j.project_id = %s
                  AND j.id <> %s
                  AND j.status IN (%s, %s)
                  AND s.status IN (%s, %s)
                  AND s.started_at IS NOT NULL
                  AND s.finished_at IS NOT NULL;
                """,
                (
                    int(job["project_id"]),
                    str(job_id),
                    JOB_STATUS_COMPLETED,
                    JOB_STATUS_FAILED,
                    STAGE_STATUS_COMPLETED,
                    STAGE_STATUS_FAILED,
                ),
            )
            rows = cur.fetchall()
    return _summarize_stage_baselines(rows, current_job)


def create_job(
    project_id: int,
    block_id: int,
    requested_by: str | None = None,
    job_type: str = "full_review",
    job_id: UUID | str | None = None,
) -> dict:
    job_id = str(job_id or uuid4())
    stage_plan = build_stage_plan()
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id FROM proyectos WHERE id = %s;", (project_id,))
            if not cur.fetchone():
                raise ValueError(f"Proyecto {project_id} no existe.")

            cur.execute("SELECT id, project_id FROM analysis_blocks WHERE id = %s;", (block_id,))
            block = cur.fetchone()
            if not block:
                raise ValueError(f"Bloque {block_id} no existe.")
            if block["project_id"] != project_id:
                raise ValueError("El bloque no pertenece al proyecto indicado.")

            _validate_required_files(cur, block_id, job_type)
            _validate_no_active_job(cur, block_id)

            cur.execute(
                """
                INSERT INTO analysis_jobs (
                    id,
                    project_id,
                    block_id,
                    requested_by,
                    job_type,
                    status,
                    current_stage,
                    progress_total
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, 0)
                RETURNING
                    id,
                    project_id,
                    block_id,
                    requested_by,
                    job_type,
                    status,
                    current_stage,
                    progress_total,
                    error_text,
                    created_at,
                    started_at,
                    finished_at;
                """,
                (job_id, project_id, block_id, requested_by, job_type, JOB_STATUS_PENDING, stage_plan[0].name),
            )
            job = cur.fetchone()

            for stage in stage_plan:
                cur.execute(
                    """
                    INSERT INTO analysis_job_stages (
                        job_id,
                        stage_name,
                        status,
                        progress,
                        progress_start,
                        progress_end,
                        queue_name,
                        worker_name
                    )
                    VALUES (%s, %s, %s, 0, %s, %s, %s, %s);
                    """,
                    (
                        job_id,
                        stage.name,
                        STAGE_STATUS_PENDING,
                        stage.progress_start,
                        stage.progress_end,
                        stage.queue_name,
                        stage.worker_name,
                    ),
                )

            cur.execute(
                """
                UPDATE analysis_blocks
                SET active_job_id = %s, status = 'queued', updated_at = now()
                WHERE id = %s;
                """,
                (job_id, block_id),
            )
            cur.execute(
                """
                INSERT INTO analysis_events (job_id, stage_name, level, message, payload_json)
                VALUES (%s, NULL, 'info', %s, %s);
                """,
                (
                    job_id,
                    "Job creado y pipeline registrado por etapas.",
                    _json_param({"project_id": project_id, "block_id": block_id, "job_type": job_type}),
                ),
            )
        conn.commit()
    return job


def update_stage_progress(
    job_id: UUID | str,
    stage_name: str,
    *,
    status: str | None = None,
    progress: int | None = None,
    message: str | None = None,
) -> dict:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    id,
                    job_id,
                    stage_name,
                    status,
                    progress,
                    progress_start,
                    progress_end,
                    queue_name,
                    worker_name,
                    retry_count,
                    log_text,
                    started_at,
                    finished_at
                FROM analysis_job_stages
                WHERE job_id = %s AND stage_name = %s;
                """,
                (str(job_id), stage_name),
            )
            stage = cur.fetchone()
            if not stage:
                raise ValueError(f"Etapa {stage_name} no existe para el job {job_id}.")

            cur.execute(
                """
                SELECT
                    id,
                    job_id,
                    stage_name,
                    status,
                    progress,
                    progress_start,
                    progress_end,
                    queue_name,
                    worker_name,
                    retry_count,
                    log_text,
                    started_at,
                    finished_at
                FROM analysis_job_stages
                WHERE job_id = %s;
                """,
                (str(job_id),),
            )
            current_stages = _sort_stages(cur.fetchall())

            new_status = status or stage["status"]
            if new_status not in {
                STAGE_STATUS_PENDING,
                STAGE_STATUS_QUEUED,
                STAGE_STATUS_RUNNING,
                STAGE_STATUS_COMPLETED,
                STAGE_STATUS_FAILED,
            }:
                raise ValueError(f"Estado de etapa no soportado: {new_status}.")
            _validate_stage_transition(current_stages, stage_name, new_status)
            new_progress = stage["progress"] if progress is None else progress
            if progress is None and new_status == STAGE_STATUS_COMPLETED:
                new_progress = 100
            started_at = stage["started_at"]
            finished_at = stage["finished_at"]
            now = datetime.utcnow()
            if new_status == STAGE_STATUS_RUNNING and started_at is None:
                started_at = now
            if new_status in {STAGE_STATUS_COMPLETED, STAGE_STATUS_FAILED}:
                finished_at = now
                if started_at is None:
                    started_at = now

            cur.execute(
                """
                UPDATE analysis_job_stages
                SET status = %s,
                    progress = %s,
                    started_at = %s,
                    finished_at = %s,
                    log_text = COALESCE(%s, log_text)
                WHERE job_id = %s AND stage_name = %s;
                """,
                (new_status, new_progress, started_at, finished_at, message, str(job_id), stage_name),
            )

            cur.execute(
                """
                SELECT
                    id,
                    job_id,
                    stage_name,
                    status,
                    progress,
                    progress_start,
                    progress_end,
                    queue_name,
                    worker_name,
                    retry_count,
                    log_text,
                    started_at,
                    finished_at
                FROM analysis_job_stages
                WHERE job_id = %s;
                """,
                (str(job_id),),
            )
            stages = _sort_stages(cur.fetchall())
            job_status, current_stage = _job_status_from_stages(stages)
            job_progress = _job_progress_from_stages(stages)

            started_job_at = now if job_status == JOB_STATUS_RUNNING else None
            finished_job_at = now if job_status in {JOB_STATUS_COMPLETED, JOB_STATUS_FAILED} else None
            cur.execute(
                """
                UPDATE analysis_jobs
                SET status = %s,
                    current_stage = %s,
                    progress_total = %s,
                    started_at = COALESCE(started_at, %s::timestamp),
                    finished_at = CASE
                        WHEN %s::timestamp IS NOT NULL THEN %s::timestamp
                        ELSE finished_at
                    END
                WHERE id = %s;
                """,
                (job_status, current_stage, job_progress, started_job_at, finished_job_at, finished_job_at, str(job_id)),
            )

            if message:
                cur.execute(
                    """
                    INSERT INTO analysis_events (job_id, stage_name, level, message, payload_json)
                    VALUES (%s, %s, 'info', %s, %s);
                    """,
                    (str(job_id), stage_name, message, _json_param({"status": new_status, "progress": new_progress})),
                )

            cur.execute("SELECT block_id FROM analysis_jobs WHERE id = %s;", (str(job_id),))
            block_id = cur.fetchone()["block_id"]
            block_status = "completed" if job_status == JOB_STATUS_COMPLETED else "running"
            if job_status == JOB_STATUS_FAILED:
                block_status = "error"
            elif job_status == JOB_STATUS_PENDING:
                block_status = "queued"
            cur.execute(
                """
                UPDATE analysis_blocks
                SET status = %s, updated_at = now()
                WHERE id = %s;
                """,
                (block_status, block_id),
            )
        conn.commit()
    return get_job(job_id)
