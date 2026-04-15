from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app_api.core.db import get_db_connection
from app_api.services.jobs_repository import (
    JOB_FILE_REQUIREMENTS,
    append_event,
    get_job,
    list_job_stages,
    update_stage_progress,
)
from app_api.services.queue_backend import QueueBackendError, enqueue_message
from domain.enums import JOB_STATUS_COMPLETED, JOB_STATUS_FAILED, JOB_STATUS_PENDING, JOB_STATUS_RUNNING, STAGE_STATUS_PENDING, STAGE_STATUS_QUEUED
from domain.model_routing import policy_for_stage
from domain.stage_graph import build_stage_plan


def build_default_stage_payloads(job_id: str) -> list[dict[str, object]]:
    payloads: list[dict[str, object]] = []
    for stage in build_stage_plan():
        payloads.append(build_stage_payload(job_id, stage.name))
    return payloads


def build_stage_payload(job_id: str, stage_name: str) -> dict[str, object]:
    stage = next(item for item in build_stage_plan() if item.name == stage_name)
    policy = policy_for_stage(stage.name)
    return {
        "job_id": job_id,
        "stage_name": stage.name,
        "depends_on": list(stage.depends_on),
        "queue_name": stage.queue_name,
        "worker_name": stage.worker_name,
        "progress_start": stage.progress_start,
        "progress_end": stage.progress_end,
        "dispatched_at": datetime.now(timezone.utc).isoformat(),
        "model_policy": {
            "provider": policy.provider,
            "model_name": policy.model_name,
            "purpose": policy.purpose,
        },
    }


def _stage_rows_by_name(job_id: str) -> dict[str, dict[str, Any]]:
    return {row["stage_name"]: row for row in list_job_stages(job_id)}


def _deps_completed(stage_name: str, by_name: dict[str, dict[str, Any]], depends_on: list[str]) -> bool:
    return all(by_name.get(dep, {}).get("status") == "completed" for dep in depends_on)


def dispatch_ready_stages(job_id: str, trigger: str = "manual") -> list[dict[str, object]]:
    job = get_job(job_id)
    if not job:
        return []
    if job["status"] in {JOB_STATUS_COMPLETED, JOB_STATUS_FAILED}:
        return []

    stage_rows = _stage_rows_by_name(job_id)
    queued_payloads: list[dict[str, object]] = []
    queue_errors: list[str] = []

    for stage in build_stage_plan():
        row = stage_rows.get(stage.name)
        if not row or row["status"] != STAGE_STATUS_PENDING:
            continue
        if not _deps_completed(stage.name, stage_rows, list(stage.depends_on)):
            continue

        payload = build_stage_payload(job_id, stage.name)
        queue_label = f"{stage.name} -> {stage.queue_name}"
        try:
            update_stage_progress(
                job_id,
                stage.name,
                status=STAGE_STATUS_QUEUED,
                progress=0,
                message=f"Etapa encolada en {stage.queue_name}.",
            )
            enqueue_message(stage.queue_name, payload)
            queued_payloads.append(payload)
        except QueueBackendError as exc:
            queue_errors.append(queue_label)
            update_stage_progress(
                job_id,
                stage.name,
                status=STAGE_STATUS_PENDING,
                progress=0,
                message=f"No se pudo encolar la etapa: {exc}",
            )
            append_event(
                job_id,
                stage.name,
                "error",
                f"Redis no disponible para {queue_label}.",
                {"trigger": trigger, "error": str(exc)},
            )

    if queued_payloads:
        append_event(
            job_id,
            None,
            "info",
            f"Dispatcher activo: {len(queued_payloads)} etapa(s) enviadas a cola.",
            {
                "trigger": trigger,
                "stages": [item["stage_name"] for item in queued_payloads],
            },
        )
    elif queue_errors:
        append_event(
            job_id,
            None,
            "warning",
            "Dispatcher sin despacho efectivo por indisponibilidad de Redis.",
            {"trigger": trigger, "stages": queue_errors},
        )

    return queued_payloads


def dispatch_pending_jobs(limit: int = 25, trigger: str = "sweep") -> dict[str, int]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id
                FROM analysis_jobs
                WHERE status IN (%s, %s)
                ORDER BY created_at ASC
                LIMIT %s;
                """,
                (JOB_STATUS_PENDING, JOB_STATUS_RUNNING, limit),
            )
            job_rows = cur.fetchall()

    jobs_scanned = 0
    stages_enqueued = 0
    for row in job_rows:
        jobs_scanned += 1
        stages_enqueued += len(dispatch_ready_stages(str(row["id"]), trigger=trigger))

    return {
        "jobs_scanned": jobs_scanned,
        "stages_enqueued": stages_enqueued,
    }


def default_job_type_for_stage_set(include_memory: bool, include_plan: bool) -> str:
    if include_memory and include_plan:
        return "full_review"
    if include_memory:
        return "memory_review"
    if include_plan:
        return "plan_review"
    return next(iter(JOB_FILE_REQUIREMENTS.keys()))
