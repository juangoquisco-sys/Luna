from __future__ import annotations

import base64
import mimetypes
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel

from . import analysis_service


app = FastAPI(title="LUNA Backend API", version="1.0.0")
BACKEND_ROOT = Path("/opt/luna").resolve()
BACKEND_ALLOWED_FILE_ROOTS = (
    (BACKEND_ROOT / "data").resolve(),
    (BACKEND_ROOT / "app" / "uploads").resolve(),
)


def _resolve_openable_file(raw_path: str) -> Path:
    if not raw_path:
        raise HTTPException(status_code=400, detail="Ruta no proporcionada")
    candidate = Path(raw_path)
    try:
        resolved = candidate.resolve()
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Ruta invalida: {exc}") from exc
    if not resolved.exists() or not resolved.is_file():
        raise HTTPException(status_code=404, detail="Archivo no disponible")
    if not any(root == resolved or root in resolved.parents for root in BACKEND_ALLOWED_FILE_ROOTS):
        raise HTTPException(status_code=403, detail="Ruta fuera de la zona permitida")
    return resolved


def _media_type_for_file(path: Path) -> str:
    explicit_mimes = {
        ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ".doc": "application/msword",
        ".pdf": "application/pdf",
        ".dxf": "application/dxf",
        ".dwg": "application/acad",
        ".json": "application/json",
        ".txt": "text/plain; charset=utf-8",
    }
    suffix = path.suffix.lower()
    if suffix in explicit_mimes:
        return explicit_mimes[suffix]
    guessed, _ = mimetypes.guess_type(path.name)
    return guessed or "application/octet-stream"


class ReviewRequest(BaseModel):
    path: str
    source_label: str
    project_name: str | None = None
    model_name: str | None = None
    rapid_mode: bool = True


class StartJobRequest(BaseModel):
    project_name: str
    word_path: str | None = None
    cad_path: str | None = None
    project_id: int | None = None
    block_name: str | None = None
    requested_by: str | None = None
    model_name: str = ""
    rapid_mode: bool = False
    selected_word_review_json_path: str | None = None
    selected_cad_review_json_path: str | None = None
    selected_word_run_id: str | None = None
    selected_cad_run_id: str | None = None


class FeedbackRequest(BaseModel):
    stage_name: str
    reviewer_user: str
    accepted: bool = False
    score: float | None = None
    notes: str | None = None


@app.get("/health")
def health() -> dict[str, object]:
    engine_status = analysis_service.get_engine_status()
    return {
        "status": "ok" if analysis_service.engine_available() else "degraded",
        "engine_available": analysis_service.engine_available(),
        "backend": "luna-backend-api",
        "provider": engine_status.get("provider", "offline"),
        "base_url": engine_status.get("base_url", ""),
        "models_count": len(engine_status.get("models", []) or []),
        "default_model": engine_status.get("default_model", ""),
    }


@app.get("/api/v1/models")
def get_models() -> dict[str, object]:
    status = analysis_service.get_engine_status()
    return {
        "provider": status.get("provider", "offline"),
        "default_model": status.get("default_model", ""),
        "items": analysis_service.list_available_models(),
    }


@app.get("/api/v1/architecture")
def architecture() -> dict[str, object]:
    return {
        "frontend": {
            "name": "streamlit-ui",
            "entrypoint": "app/main.py",
            "responsibilities": [
                "autenticacion y sesion visual",
                "carga de archivos",
                "progreso y paneles",
                "administracion de proyectos y monitoreo",
            ],
        },
        "backend": {
            "name": "luna-backend-api",
            "entrypoint": "luna/backend_api.py",
            "responsibilities": [
                "revision individual de documentos",
                "inicio y control de jobs IA",
                "historial, observaciones, evidencias e informes",
                "integracion con luna.web_app y background_worker",
            ],
        },
        "engine": {
            "module": "luna/web_app.py",
            "worker": "luna/background_worker.py",
        },
    }


@app.post("/api/v1/reviews/document")
def review_document(request: ReviewRequest) -> dict[str, object]:
    result = analysis_service.review_document(
        Path(request.path),
        request.source_label,
        project_name=request.project_name,
        model_name=request.model_name,
        rapid_mode=request.rapid_mode,
    )
    if result.get("marked_docx_bytes"):
        result = dict(result)
        result["marked_docx_base64"] = base64.b64encode(result.pop("marked_docx_bytes")).decode("ascii")
    return result


@app.post("/api/v1/jobs")
def start_job(request: StartJobRequest) -> dict[str, object]:
    result = analysis_service.start_analysis_job(
        request.project_name,
        Path(request.word_path) if request.word_path else None,
        Path(request.cad_path) if request.cad_path else None,
        project_id=request.project_id,
        block_name=request.block_name,
        requested_by=request.requested_by,
        model_name=request.model_name,
        rapid_mode=request.rapid_mode,
        selected_review_json_paths={
            "word": Path(request.selected_word_review_json_path) if request.selected_word_review_json_path else None,
            "cad": Path(request.selected_cad_review_json_path) if request.selected_cad_review_json_path else None,
        },
        selected_review_run_ids={
            "word": request.selected_word_run_id or "",
            "cad": request.selected_cad_run_id or "",
        },
    )
    if "error" in result:
        raise HTTPException(status_code=400, detail=result["error"])
    return result


@app.get("/api/v1/jobs/{job_id}")
def get_job(job_id: str) -> dict[str, object]:
    result = analysis_service.load_job_status(job_id)
    if result is None:
        raise HTTPException(status_code=404, detail="Sesión no encontrada")
    return result


@app.post("/api/v1/jobs/{job_id}/cancel")
def cancel_job(job_id: str) -> dict[str, object]:
    result = analysis_service.cancel_analysis_job(job_id)
    if "error" in result:
        raise HTTPException(status_code=400, detail=result["error"])
    return result


@app.post("/api/v1/jobs/{job_id}/retry")
def retry_job(job_id: str) -> dict[str, object]:
    result = analysis_service.retry_analysis_job(job_id)
    if "error" in result:
        raise HTTPException(status_code=400, detail=result["error"])
    return result


@app.get("/api/v1/jobs/{job_id}/observations")
def get_job_observations(job_id: str) -> dict[str, object]:
    return {"items": analysis_service.list_job_observations(job_id)}


@app.get("/api/v1/jobs/{job_id}/stages")
def get_job_stages(job_id: str) -> dict[str, object]:
    return {"items": analysis_service.list_job_stages(job_id)}


@app.get("/api/v1/jobs/{job_id}/events")
def get_job_events(job_id: str) -> dict[str, object]:
    return {"items": analysis_service.list_job_events(job_id)}


@app.get("/api/v1/jobs/{job_id}/baselines")
def get_job_stage_baselines(job_id: str) -> dict[str, object]:
    return {"items": analysis_service.get_job_stage_baselines(job_id)}


@app.get("/api/v1/jobs/{job_id}/llm-runs")
def get_job_llm_runs(job_id: str, stage_name: str | None = None) -> dict[str, object]:
    return {"items": analysis_service.list_job_llm_runs(job_id, stage_name=stage_name)}


@app.get("/api/v1/jobs/{job_id}/artifacts")
def get_job_artifacts(job_id: str, artifact_type: str | None = None) -> dict[str, object]:
    return {"items": analysis_service.list_job_artifacts(job_id, artifact_type=artifact_type)}


@app.get("/api/v1/jobs/{job_id}/feedback")
def get_job_feedback(job_id: str) -> dict[str, object]:
    return {"items": analysis_service.list_job_feedback(job_id)}


@app.post("/api/v1/jobs/{job_id}/feedback")
def post_job_feedback(job_id: str, request: FeedbackRequest) -> dict[str, object]:
    result = analysis_service.create_job_feedback(
        job_id=job_id,
        stage_name=request.stage_name,
        reviewer_user=request.reviewer_user,
        accepted=request.accepted,
        score=request.score,
        notes=request.notes,
    )
    if "error" in result:
        raise HTTPException(status_code=400, detail=result["error"])
    return result


@app.get("/api/v1/jobs/{job_id}/evidences")
def get_job_evidences(job_id: str) -> dict[str, object]:
    return {"items": analysis_service.get_job_evidences(job_id)}


@app.get("/api/v1/jobs/{job_id}/report")
def get_job_report(job_id: str) -> Response:
    content = analysis_service.get_job_report_bytes(job_id)
    if not content:
        raise HTTPException(status_code=404, detail="Informe no disponible")
    return Response(
        content=content,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f'attachment; filename="Informe_{job_id}.docx"'},
    )


@app.get("/api/v1/open-file")
def open_file(path: str = Query(...), download: bool = Query(default=False)) -> FileResponse:
    resolved = _resolve_openable_file(path)
    disposition = "attachment" if download else "inline"
    return FileResponse(
        path=resolved,
        filename=resolved.name,
        media_type=_media_type_for_file(resolved),
        headers={"Content-Disposition": f'{disposition}; filename="{resolved.name}"'},
    )


@app.get("/api/v1/history")
def get_history(
    project_name: str | None = None,
    status: str | None = None,
    limit: int = Query(default=100, ge=1, le=500),
) -> dict[str, object]:
    return {"items": analysis_service.list_sessions(project_name=project_name, status=status, limit=limit)}


@app.get("/api/v1/pipeline/queue-health")
def get_pipeline_queue_health() -> dict[str, object]:
    return analysis_service.get_pipeline_queue_health()


@app.get("/api/v1/runtime/local-programs")
def get_local_programs_runtime() -> dict[str, object]:
    return analysis_service.get_local_program_status()
