from urllib.parse import quote
from luna import analysis_service
from app.core.api_client import backend_api_disponible, _backend_json, _backend_bytes

def load_job_observations(job_id: str) -> list[dict]:
    if backend_api_disponible():
        return _backend_json("GET", f"/api/v1/jobs/{job_id}/observations", timeout=10).get("items", [])
    return analysis_service.list_job_observations(job_id)

def load_job_stages(job_id: str) -> list[dict]:
    if backend_api_disponible():
        return _backend_json("GET", f"/api/v1/jobs/{job_id}/stages", timeout=10).get("items", [])
    return analysis_service.list_job_stages(job_id)

def load_job_events(job_id: str) -> list[dict]:
    if backend_api_disponible():
        return _backend_json("GET", f"/api/v1/jobs/{job_id}/events", timeout=10).get("items", [])
    return analysis_service.list_job_events(job_id)

def load_job_stage_baselines(job_id: str) -> list[dict]:
    if backend_api_disponible():
        return _backend_json("GET", f"/api/v1/jobs/{job_id}/baselines", timeout=10).get("items", [])
    return analysis_service.get_job_stage_baselines(job_id)

def load_job_llm_runs(job_id: str, stage_name: str | None = None) -> list[dict]:
    if backend_api_disponible():
        suffix = f"?stage_name={quote(stage_name)}" if stage_name else ""
        return _backend_json("GET", f"/api/v1/jobs/{job_id}/llm-runs{suffix}", timeout=10).get("items", [])
    return analysis_service.list_job_llm_runs(job_id, stage_name=stage_name)

def load_job_artifacts(job_id: str, artifact_type: str | None = None) -> list[dict]:
    if backend_api_disponible():
        suffix = f"?artifact_type={quote(artifact_type)}" if artifact_type else ""
        return _backend_json("GET", f"/api/v1/jobs/{job_id}/artifacts{suffix}", timeout=10).get("items", [])
    return analysis_service.list_job_artifacts(job_id, artifact_type=artifact_type)

def load_job_feedback(job_id: str) -> list[dict]:
    if backend_api_disponible():
        return _backend_json("GET", f"/api/v1/jobs/{job_id}/feedback", timeout=10).get("items", [])
    return analysis_service.list_job_feedback(job_id)

def submit_job_feedback(
    job_id: str,
    *,
    stage_name: str,
    reviewer_user: str,
    accepted: bool,
    score: float | None = None,
    notes: str | None = None,
) -> dict:
    payload = {
        "stage_name": stage_name,
        "reviewer_user": reviewer_user,
        "accepted": accepted,
        "score": score,
        "notes": notes,
    }
    if backend_api_disponible():
        return _backend_json("POST", f"/api/v1/jobs/{job_id}/feedback", payload=payload, timeout=10)
    return analysis_service.create_job_feedback(
        job_id=job_id,
        stage_name=stage_name,
        reviewer_user=reviewer_user,
        accepted=accepted,
        score=score,
        notes=notes,
    )

def load_pipeline_queue_health() -> dict:
    if backend_api_disponible():
        return _backend_json("GET", "/api/v1/pipeline/queue-health", timeout=10)
    return analysis_service.get_pipeline_queue_health()

def load_job_evidences(job_id: str) -> list[dict]:
    if backend_api_disponible():
        return _backend_json("GET", f"/api/v1/jobs/{job_id}/evidences", timeout=10).get("items", [])
    return analysis_service.get_job_evidences(job_id)

def load_job_report_bytes(job_id: str) -> bytes | None:
    if backend_api_disponible():
        try:
            return _backend_bytes(f"/api/v1/jobs/{job_id}/report", timeout=30)
        except Exception:
            return None
    return analysis_service.get_job_report_bytes(job_id)

def list_analysis_history(project_name: str | None = None, status: str | None = None, limit: int = 100) -> list[dict]:
    if backend_api_disponible():
        params = []
        if project_name:
            params.append(f"project_name={quote(project_name)}")
        if status:
            params.append(f"status={quote(status)}")
        params.append(f"limit={limit}")
        return _backend_json("GET", f"/api/v1/history?{'&'.join(params)}", timeout=10).get("items", [])
    return analysis_service.list_sessions(project_name=project_name, status=status, limit=limit)

def retry_analysis_job(job_id: str) -> dict:
    if backend_api_disponible():
        return _backend_json("POST", f"/api/v1/jobs/{job_id}/retry", timeout=15)
    return analysis_service.retry_analysis_job(job_id)

def cancel_analysis_job(job_id: str) -> dict:
    if backend_api_disponible():
        return _backend_json("POST", f"/api/v1/jobs/{job_id}/cancel", timeout=10)
    return analysis_service.cancel_analysis_job(job_id)
