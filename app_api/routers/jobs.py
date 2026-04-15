from __future__ import annotations

from fastapi import APIRouter, HTTPException

from app_api.schemas import EventRecord, JobCreate, JobStageSummary, JobSummary, LlmRunRecord, StageProgressUpdate
from app_api.services.llm_runs_repository import list_llm_runs
from app_api.services.jobs_repository import (
    create_job,
    get_job,
    list_job_events,
    list_job_stages,
    list_jobs,
    update_stage_progress,
)
from app_api.services.orchestrator import build_default_stage_payloads, dispatch_pending_jobs, dispatch_ready_stages

router = APIRouter()


@router.get("/status")
def status() -> dict[str, str]:
    return {"module": "jobs", "status": "ready"}


@router.get("/default-pipeline")
def default_pipeline() -> dict[str, object]:
    return {"stages": build_default_stage_payloads("demo-job")}


@router.get("/", response_model=list[JobSummary])
def jobs_index(project_id: int | None = None, block_id: int | None = None, limit: int = 50) -> list[dict]:
    return list_jobs(project_id=project_id, block_id=block_id, limit=limit)


@router.post("/", response_model=JobSummary)
def jobs_create(payload: JobCreate) -> dict:
    try:
        job = create_job(
            project_id=payload.project_id,
            block_id=payload.block_id,
            requested_by=payload.requested_by,
            job_type=payload.job_type,
        )
        dispatch_ready_stages(str(job["id"]), trigger="jobs-create")
        refreshed = get_job(str(job["id"]))
        return refreshed or job
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/{job_id}", response_model=JobSummary | None)
def jobs_detail(job_id: str) -> dict | None:
    job = get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"Job {job_id} no encontrado.")
    return job


@router.get("/{job_id}/stages", response_model=list[JobStageSummary])
def jobs_stages(job_id: str) -> list[dict]:
    return list_job_stages(job_id)


@router.get("/{job_id}/events", response_model=list[EventRecord])
def jobs_events(job_id: str) -> list[dict]:
    return list_job_events(job_id)


@router.get("/{job_id}/llm-runs", response_model=list[LlmRunRecord])
def jobs_llm_runs(job_id: str, stage_name: str | None = None) -> list[dict]:
    return list_llm_runs(job_id, stage_name=stage_name)


@router.post("/{job_id}/stages/{stage_name}", response_model=JobSummary)
def jobs_update_stage(job_id: str, stage_name: str, payload: StageProgressUpdate) -> dict:
    try:
        return update_stage_progress(
            job_id,
            stage_name,
            status=payload.status,
            progress=payload.progress,
            message=payload.message,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/{job_id}/dispatch")
def jobs_dispatch(job_id: str) -> dict[str, object]:
    job = get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"Job {job_id} no encontrado.")
    queued = dispatch_ready_stages(job_id, trigger="jobs-dispatch")
    return {"job_id": job_id, "queued": len(queued), "stages": [item["stage_name"] for item in queued]}


@router.post("/dispatch/pending")
def jobs_dispatch_pending(limit: int = 25) -> dict[str, int]:
    return dispatch_pending_jobs(limit=limit, trigger="jobs-dispatch-pending")
