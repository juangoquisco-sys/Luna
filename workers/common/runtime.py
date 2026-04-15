from __future__ import annotations

import os
import sys
import time
import traceback
from typing import Any

from app_api.services.artifacts_repository import upsert_artifact
from app_api.services.jobs_repository import append_event, get_job, list_job_stages, update_stage_progress
from app_api.services.orchestrator import dispatch_ready_stages
from app_api.services.queue_backend import QueueBackendError, dequeue_message
from domain.enums import STAGE_STATUS_COMPLETED, STAGE_STATUS_FAILED, STAGE_STATUS_RUNNING
from domain.stage_graph import STAGE_GRAPH
from workers.common.stage_handlers import execute_stage


def _current_stage_state(job_id: str, stage_name: str) -> dict[str, Any] | None:
    return next((row for row in list_job_stages(job_id) if row["stage_name"] == stage_name), None)


def _reporter(job_id: str, stage_name: str):
    def emit(progress: int, message: str | None = None) -> None:
        update_stage_progress(
            job_id,
            stage_name,
            status=STAGE_STATUS_RUNNING,
            progress=max(0, min(100, int(progress))),
            message=message,
        )

    return emit


def _process_payload(worker_name: str, expected_stage: str, payload: dict[str, Any]) -> None:
    job_id = str(payload.get("job_id") or "").strip()
    stage_name = str(payload.get("stage_name") or "").strip()
    if not job_id or stage_name != expected_stage:
        return

    job = get_job(job_id)
    if not job:
        return

    stage_state = _current_stage_state(job_id, stage_name)
    if not stage_state:
        return
    if stage_state["status"] in {STAGE_STATUS_COMPLETED, STAGE_STATUS_RUNNING, STAGE_STATUS_FAILED}:
        return

    append_event(
        job_id,
        stage_name,
        "info",
        f"{worker_name} tomo la etapa {stage_name}.",
        {"worker_name": worker_name},
    )
    update_stage_progress(
        job_id,
        stage_name,
        status=STAGE_STATUS_RUNNING,
        progress=max(5, int(stage_state.get("progress", 0) or 0)),
        message=f"{worker_name} ejecutando {stage_name}.",
    )

    try:
        result = execute_stage(job, stage_name, _reporter(job_id, stage_name))
        for artifact in result.artifacts:
            upsert_artifact(
                job_id=job_id,
                block_id=int(job["block_id"]),
                stage_name=stage_name,
                artifact_type=artifact.artifact_type,
                path=str(artifact.path),
                mime_type=artifact.mime_type,
                size_bytes=artifact.path.stat().st_size if artifact.path.exists() else 0,
                meta_json=artifact.meta_json,
            )
        update_stage_progress(
            job_id,
            stage_name,
            status=STAGE_STATUS_COMPLETED,
            progress=100,
            message=result.message,
        )
        append_event(
            job_id,
            stage_name,
            "info",
            result.message,
            {"worker_name": worker_name, "artifacts": [item.artifact_type for item in result.artifacts]},
        )
        dispatch_ready_stages(job_id, trigger=f"{worker_name}:{stage_name}")
    except Exception as exc:
        details = traceback.format_exc(limit=8)
        update_stage_progress(
            job_id,
            stage_name,
            status=STAGE_STATUS_FAILED,
            progress=max(5, int(stage_state.get("progress", 0) or 0)),
            message=str(exc),
        )
        append_event(
            job_id,
            stage_name,
            "error",
            f"Fallo en etapa {stage_name}: {exc}",
            {"worker_name": worker_name, "traceback": details},
        )


def run_worker(worker_name: str, stage_name: str) -> int:
    heartbeat_seconds = max(10, int(os.getenv("LUNA_WORKER_HEARTBEAT_SEC", "30")))
    queue_name = STAGE_GRAPH[stage_name].queue_name
    sys.stdout.write(f"{worker_name} ready for stage {stage_name} on {queue_name}\n")
    sys.stdout.flush()

    while True:
        try:
            payload = dequeue_message(queue_name, timeout=heartbeat_seconds)
        except QueueBackendError as exc:
            sys.stdout.write(f"{worker_name} queue unavailable: {exc}\n")
            sys.stdout.flush()
            time.sleep(heartbeat_seconds)
            continue

        if not payload:
            sys.stdout.write(f"{worker_name} idle heartbeat for stage {stage_name}\n")
            sys.stdout.flush()
            continue

        _process_payload(worker_name, stage_name, payload)
    return 0
