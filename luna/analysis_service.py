from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from luna.document_review_runtime import run_document_review
from luna.platform_runtime import (
    ensure_platform_job,
    get_platform_job_context,
    list_platform_history,
    persist_report_artifact,
    sync_platform_job,
)

try:
    from . import web_app as _wa

    _ENGINE_AVAILABLE = True
except Exception:
    _wa = None  # type: ignore[assignment]
    _ENGINE_AVAILABLE = False


REPO_DIR = Path(__file__).resolve().parents[1]
JOB_STORAGE_ROOT = REPO_DIR / "data" / "jobs"
_PLATFORM_STAGE_LABELS = {
    "memory_extract": "Extraccion de memoria",
    "memory_review": "Revision de memoria",
    "plan_extract": "Extraccion de planos",
    "plan_review": "Revision de planos",
    "compare_review": "Compatibilizacion",
    "quality_gate": "Control de calidad",
    "final_report": "Reporte final",
}


def _skip_worker_pid_reconcile() -> bool:
    return Path("/.dockerenv").exists() or os.getenv("LUNA_SKIP_PID_RECONCILE", "0") == "1"


def engine_available() -> bool:
    return _ENGINE_AVAILABLE and _wa is not None


def get_local_program_status() -> dict[str, Any]:
    if not engine_available():
        return {
            "runtime": {"platform": "", "platform_release": "", "python_version": ""},
            "document_support": [],
            "programs": [],
            "libraries": [],
            "error": "Motor local no disponible",
        }
    try:
        return _wa.get_local_program_status()
    except Exception as exc:
        return {
            "runtime": {"platform": "", "platform_release": "", "python_version": ""},
            "document_support": [],
            "programs": [],
            "libraries": [],
            "error": str(exc),
        }


def _pipeline_mode() -> str:
    return (os.getenv("LUNA_PIPELINE_MODE", "legacy") or "legacy").strip().lower()


def _platform_pipeline_enabled() -> bool:
    return _pipeline_mode() == "platform"


def _platform_status_payload(job_id: str) -> dict[str, Any] | None:
    if not _platform_pipeline_enabled():
        return None

    from app_api.services.jobs_repository import get_job, list_job_events, list_job_stages

    job = get_job(job_id)
    if not job:
        return None

    stages = list_job_stages(job_id)
    events = list_job_events(job_id)[:10]
    latest_event = events[0] if events else None
    current_stage = job.get("current_stage")
    stage_label = _PLATFORM_STAGE_LABELS.get(str(current_stage), str(current_stage or "pipeline"))

    status = str(job.get("status") or "pending")
    if status == "completed":
        estado = "completado"
        estado_texto = "Analisis por etapas completado."
    elif status == "failed":
        estado = "error"
        estado_texto = str(job.get("error_text") or f"Error durante {stage_label}.")
    elif status == "running":
        estado = "procesando"
        estado_texto = f"Trabajando en {stage_label}."
    else:
        queued_stage = next((row["stage_name"] for row in stages if row["status"] == "queued"), current_stage)
        queued_label = _PLATFORM_STAGE_LABELS.get(str(queued_stage), str(queued_stage or "dispatcher"))
        estado = "procesando"
        estado_texto = f"Trabajando en segundo plano: {queued_label}."

    ordered_messages = [str(item.get("message") or "") for item in reversed(events) if item.get("message")]
    log_text = "\n".join(ordered_messages).strip() or estado_texto
    ultima_actividad = ""
    if latest_event and latest_event.get("created_at"):
        ultima_actividad = latest_event["created_at"].isoformat()

    return {
        "estado": estado,
        "progreso": int(job.get("progress_total") or 0),
        "estado_texto": estado_texto,
        "error": estado_texto if estado == "error" else "",
        "observaciones": [],
        "log": log_text,
        "ultima_actividad": ultima_actividad,
        "fecha_inicio": job["created_at"].isoformat() if job.get("created_at") else "",
        "worker_vivo": estado == "procesando",
        "background": True,
        "pipeline_mode": "platform",
    }


def _cancel_platform_job(job_id: str) -> dict[str, Any] | None:
    if not _platform_pipeline_enabled():
        return None

    from app_api.services.jobs_repository import append_event, get_job, list_job_stages, update_stage_progress

    job = get_job(job_id)
    if not job:
        return None

    candidate = next(
        (
            row
            for row in list_job_stages(job_id)
            if row["status"] in {"running", "queued", "pending"}
        ),
        None,
    )
    if candidate:
        update_stage_progress(
            job_id,
            candidate["stage_name"],
            status="failed",
            progress=int(candidate.get("progress", 0) or 0),
            message="Cancelado por el usuario",
        )
    append_event(job_id, None, "warning", "Job cancelado por el usuario.", {"source": "analysis_service"})
    return {"status": "cancelled"}


def list_available_models() -> list[str]:
    if not engine_available():
        return []
    try:
        return _wa.list_available_models()
    except Exception:
        return []


def get_engine_status() -> dict[str, Any]:
    if not engine_available():
        return {
            "provider": "offline",
            "base_url": "",
            "models": [],
            "available": False,
            "default_model": "",
        }
    try:
        return _wa.get_llm_status()
    except Exception:
        return {
            "provider": "unknown",
            "base_url": "",
            "models": [],
            "available": False,
            "default_model": "",
        }


def _job_storage_dir(job_id: str) -> Path:
    path = JOB_STORAGE_ROOT / job_id
    path.mkdir(parents=True, exist_ok=True)
    return path


def archive_job_inputs(
    job_id: str,
    project_id: int | None,
    project_name: str,
    word_path: Path | None,
    cad_path: Path | None,
    model_name: str,
    rapid_mode: bool,
    selected_review_json_paths: dict[str, Path | None] | None = None,
    selected_review_run_ids: dict[str, str] | None = None,
) -> tuple[Path | None, Path | None]:
    job_dir = _job_storage_dir(job_id)
    inputs_dir = job_dir / "inputs"
    inputs_dir.mkdir(parents=True, exist_ok=True)

    archived_word = None
    archived_cad = None
    if word_path and word_path.exists():
        archived_word = inputs_dir / f"memoria__{word_path.name}"
        shutil.copy2(word_path, archived_word)
    if cad_path and cad_path.exists():
        archived_cad = inputs_dir / f"plano__{cad_path.name}"
        shutil.copy2(cad_path, archived_cad)

    manifest = {
        "job_id": job_id,
        "project_id": project_id,
        "project_name": project_name,
        "created_at": datetime.now().isoformat(),
        "mode": {"modelo": model_name or "auto", "modo_rapido": bool(rapid_mode)},
        "source_files": {
            "memoria_original": str(word_path) if word_path else "",
            "plano_original": str(cad_path) if cad_path else "",
            "memoria_archivada": str(archived_word) if archived_word else "",
            "plano_archivado": str(archived_cad) if archived_cad else "",
        },
        "selected_review_inputs": {
            "word_review_json": str((selected_review_json_paths or {}).get("word") or ""),
            "cad_review_json": str((selected_review_json_paths or {}).get("cad") or ""),
            "word_run_id": str((selected_review_run_ids or {}).get("word") or ""),
            "cad_run_id": str((selected_review_run_ids or {}).get("cad") or ""),
        },
    }
    (job_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return archived_word, archived_cad


def review_document(
    path: Path,
    source_label: str,
    project_name: str | None = None,
    model_name: str | None = None,
    rapid_mode: bool = True,
) -> dict[str, Any]:
    if not engine_available():
        return {"error": "Motor IA no disponible", "path": str(path)}
    return run_document_review(
        path,
        source_label,
        nombre=project_name or path.stem,
        modelo=model_name,
        modo_rapido=rapid_mode,
    )


def start_analysis_job(
    project_name: str,
    word_path: Path | None,
    cad_path: Path | None,
    project_id: int | None = None,
    block_name: str | None = None,
    requested_by: str | None = None,
    model_name: str = "",
    rapid_mode: bool = False,
    python_executable: str | None = None,
    selected_review_json_paths: dict[str, Path | None] | None = None,
    selected_review_run_ids: dict[str, str] | None = None,
) -> dict[str, Any]:
    if not engine_available() and not _platform_pipeline_enabled():
        return {"error": "Motor IA no disponible"}

    safe_name = "".join(c for c in project_name if c.isalnum() or c in " _-").strip().replace(" ", "_")
    job_id = str(uuid.uuid4())

    try:
        archived_word_path, archived_cad_path = archive_job_inputs(
            job_id,
            project_id,
            project_name,
            word_path,
            cad_path,
            model_name,
            rapid_mode,
            selected_review_json_paths=selected_review_json_paths,
            selected_review_run_ids=selected_review_run_ids,
        )
    except Exception as exc:
        return {"error": f"No se pudieron archivar los archivos del análisis: {exc}"}

    plan_paths = [str(archived_cad_path)] if archived_cad_path and archived_cad_path.exists() else []
    memory_paths = [str(archived_word_path)] if archived_word_path and archived_word_path.exists() else []
    if not plan_paths and not memory_paths:
        return {"error": "Sin archivos archivados para analizar"}

    try:
        ensure_platform_job(
            job_id=job_id,
            project_name=project_name,
            project_id=project_id,
            block_name=block_name,
            requested_by=requested_by,
            word_path=word_path,
            cad_path=cad_path,
            archived_word_path=archived_word_path,
            archived_cad_path=archived_cad_path,
            model_name=model_name,
            rapid_mode=rapid_mode,
            selected_review_json_paths=selected_review_json_paths,
            selected_review_run_ids=selected_review_run_ids,
        )
    except ValueError as exc:
        return {"error": str(exc)}

    plan_name = cad_path.name if cad_path else "-"
    memory_name = word_path.name if word_path else "-"

    if _platform_pipeline_enabled():
        from app_api.services.orchestrator import dispatch_ready_stages

        try:
            dispatch_ready_stages(job_id, trigger="legacy-ui-platform")
        except Exception as exc:
            return {"error": f"No se pudo despachar el job a la plataforma: {exc}"}
        return {"job_id": job_id}

    with sqlite3.connect(_wa.DB_PATH) as conn:
        conn.execute(
            """INSERT INTO sesiones (id, nombre, archivo_plano, archivo_memoria,
                   ruta_plano, ruta_memoria, estado, fecha_inicio)
               VALUES (?, ?, ?, ?, ?, ?, 'procesando', ?)""",
            (
                job_id,
                project_name,
                plan_name,
                memory_name,
                json.dumps(plan_paths),
                json.dumps(memory_paths),
                datetime.now().isoformat(),
            ),
        )
        conn.commit()

    _wa.jobs[job_id] = {
        "estado": "procesando",
        "progreso": 5,
        "log": "Archivos recibidos. Analisis enviado a segundo plano.\n",
        "estado_texto": "Analisis en segundo plano...",
        "observaciones": [],
        "background": True,
    }
    command = [
        python_executable or sys.executable,
        "-m",
        "luna.background_worker",
        job_id,
        safe_name,
        json.dumps(plan_paths),
        json.dumps(memory_paths),
        model_name or "",
        "1" if rapid_mode else "0",
    ]
    popen_kwargs: dict[str, Any] = {
        "cwd": str(REPO_DIR),
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
    }
    if os.name == "nt":
        popen_kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    try:
        subprocess.Popen(command, **popen_kwargs)
    except Exception as exc:
        with sqlite3.connect(_wa.DB_PATH) as conn:
            conn.execute(
                "UPDATE sesiones SET estado='error', fecha_fin=? WHERE id=?",
                (datetime.now().isoformat(), job_id),
            )
            conn.commit()
        sync_platform_job(
            job_id,
            legacy_status="error",
            progress_total=0,
            status_text="No se pudo iniciar el análisis en segundo plano",
            error_text=str(exc),
            started_at=datetime.now().isoformat(),
            finished_at=datetime.now().isoformat(),
        )
        return {"error": f"No se pudo iniciar el analisis en segundo plano: {exc}"}
    return {"job_id": job_id}


def load_job_status(job_id: str) -> dict[str, Any] | None:
    platform_payload = _platform_status_payload(job_id)
    if platform_payload is not None:
        return platform_payload
    if not engine_available():
        return None
    try:
        with sqlite3.connect(_wa.DB_PATH) as conn:
            row = conn.execute(
                "SELECT estado, total_obs, fecha_fin, fecha_inicio, "
                "COALESCE(progreso,0), COALESCE(log_texto,''), COALESCE(estado_texto,''), "
                "COALESCE(ultima_actividad,''), COALESCE(worker_pid,0) "
                "FROM sesiones WHERE id=?",
                (job_id,),
            ).fetchone()
            if not row:
                return None
            obs_rows = conn.execute(
                "SELECT titulo, tipo, severidad, ubicacion, descripcion, recomendacion, "
                "COALESCE(elemento,''), COALESCE(memoria_calculo,''), "
                "COALESCE(plano_cad,''), COALESCE(estado_obs,'') "
                "FROM observaciones WHERE sesion_id=? ORDER BY id",
                (job_id,),
            ).fetchall()
    except Exception:
        return None

    estado, total_obs, fecha_fin, fecha_inicio, progreso, log_texto, estado_texto, ultima_actividad, worker_pid = row
    worker_alive = True
    if worker_pid and estado == "procesando" and not _skip_worker_pid_reconcile():
        try:
            os.kill(int(worker_pid), 0)
        except (OSError, ProcessLookupError):
            worker_alive = False
        except Exception:
            worker_alive = True

    if estado == "procesando" and worker_pid and not worker_alive:
        with sqlite3.connect(_wa.DB_PATH) as conn:
            conn.execute(
                "UPDATE sesiones SET estado='error', fecha_fin=?, "
                "estado_texto='Proceso worker detenido inesperadamente' WHERE id=?",
                (datetime.now().isoformat(), job_id),
            )
            conn.commit()
        payload = {
            "estado": "error",
            "progreso": progreso,
            "estado_texto": "Proceso detenido",
            "error": "El proceso worker se detuvo inesperadamente. Puedes volver a compatibilizar.",
            "observaciones": [],
            "log": log_texto,
            "ultima_actividad": ultima_actividad,
            "fecha_inicio": fecha_inicio,
            "worker_vivo": False,
            "background": True,
        }
        sync_platform_job(
            job_id,
            legacy_status=payload["estado"],
            progress_total=payload["progreso"],
            status_text=payload["estado_texto"],
            error_text=payload["error"],
            started_at=fecha_inicio,
            finished_at=datetime.now().isoformat(),
            log_text=payload["log"],
        )
        return payload

    if estado == "procesando":
        try:
            started_at = datetime.fromisoformat(fecha_inicio)
            minutes = (datetime.now() - started_at).total_seconds() / 60
            if minutes > 60 and progreso < 50:
                with sqlite3.connect(_wa.DB_PATH) as conn:
                    conn.execute(
                        "UPDATE sesiones SET estado='error', fecha_fin=?, "
                        "estado_texto='Timeout: el análisis tardó más de 60 minutos sin completarse' "
                        "WHERE id=?",
                        (datetime.now().isoformat(), job_id),
                    )
                    conn.commit()
                payload = {
                    "estado": "error",
                    "progreso": progreso,
                    "estado_texto": "Timeout (>60 min). Intenta con un modelo más pequeño o archivos más livianos.",
                    "error": f"El análisis tardó {minutes:.0f} minutos sin completarse.",
                    "observaciones": [],
                    "log": log_texto,
                    "ultima_actividad": ultima_actividad,
                    "fecha_inicio": fecha_inicio,
                    "worker_vivo": worker_alive,
                    "background": True,
                }
                sync_platform_job(
                    job_id,
                    legacy_status=payload["estado"],
                    progress_total=payload["progreso"],
                    status_text=payload["estado_texto"],
                    error_text=payload["error"],
                    started_at=fecha_inicio,
                    finished_at=datetime.now().isoformat(),
                    log_text=payload["log"],
                )
                return payload
        except Exception:
            pass

    observations = [
        {
            "titulo_ia": item[0],
            "tipo": item[1],
            "severidad": item[2],
            "ubicacion": item[3],
            "resumen_ia": item[4],
            "recomendacion_ia": item[5],
            "elemento": item[6],
            "memoria_calculo": item[7],
            "plano_cad": item[8],
            "estado_obs": item[9],
        }
        for item in obs_rows
    ]
    if estado == "completado":
        payload = {
            "estado": "completado",
            "progreso": 100,
            "estado_texto": f"Analisis completado: {total_obs or len(observations)} observaciones",
            "observaciones": observations,
            "log": log_texto or f"Termino en segundo plano: {fecha_fin or ''}".strip(),
            "ultima_actividad": ultima_actividad,
            "fecha_inicio": fecha_inicio,
            "worker_vivo": worker_alive,
            "background": True,
        }
        sync_platform_job(
            job_id,
            legacy_status=payload["estado"],
            progress_total=payload["progreso"],
            status_text=payload["estado_texto"],
            started_at=fecha_inicio,
            finished_at=fecha_fin,
            observations_count=len(observations),
            log_text=payload["log"],
            evidence_items=get_job_evidences(job_id),
        )
        return payload
    if estado == "error":
        error_text = estado_texto if estado_texto and estado_texto != "Iniciando..." else "Error en el analisis"
        payload = {
            "estado": "error",
            "progreso": progreso,
            "estado_texto": error_text,
            "error": error_text,
            "observaciones": [],
            "log": log_texto or f"Fallo en segundo plano: {fecha_fin or ''}".strip(),
            "ultima_actividad": ultima_actividad,
            "fecha_inicio": fecha_inicio,
            "worker_vivo": worker_alive,
            "background": True,
        }
        sync_platform_job(
            job_id,
            legacy_status=payload["estado"],
            progress_total=payload["progreso"],
            status_text=payload["estado_texto"],
            error_text=payload["error"],
            started_at=fecha_inicio,
            finished_at=fecha_fin,
            log_text=payload["log"],
            evidence_items=get_job_evidences(job_id),
        )
        return payload
    active_log = log_texto if log_texto and log_texto != "Iniciando..." else "Enviando documentos al backend IA..."
    payload = {
        "estado": "procesando",
        "progreso": max(progreso, 5),
        "estado_texto": estado_texto if estado_texto and estado_texto != "Iniciando..." else "Analisis en curso...",
        "observaciones": [],
        "log": active_log,
        "ultima_actividad": ultima_actividad,
        "fecha_inicio": fecha_inicio,
        "worker_vivo": worker_alive,
        "background": True,
    }
    sync_platform_job(
        job_id,
        legacy_status=payload["estado"],
        progress_total=payload["progreso"],
        status_text=payload["estado_texto"],
        started_at=fecha_inicio,
        log_text=payload["log"],
    )
    return payload


def reconcile_stale_background_jobs() -> int:
    if not engine_available():
        return 0
    if _skip_worker_pid_reconcile():
        return 0

    updated_count = 0
    now_iso = datetime.now().isoformat()
    try:
        with sqlite3.connect(_wa.DB_PATH) as conn:
            rows = conn.execute(
                "SELECT id, COALESCE(worker_pid, 0), COALESCE(estado_texto, '') "
                "FROM sesiones WHERE estado='procesando'"
            ).fetchall()
            for job_id, worker_pid, estado_texto in rows:
                if not worker_pid:
                    continue
                try:
                    os.kill(int(worker_pid), 0)
                    continue
                except OSError:
                    pass
                conn.execute(
                    "UPDATE sesiones SET estado='error', fecha_fin=?, estado_texto=? WHERE id=?",
                    (
                        now_iso,
                        estado_texto or "Proceso worker detenido inesperadamente",
                        job_id,
                    ),
                )
                sync_platform_job(
                    job_id,
                    legacy_status="error",
                    progress_total=0,
                    status_text=estado_texto or "Proceso worker detenido inesperadamente",
                    error_text=estado_texto or "Proceso worker detenido inesperadamente",
                    finished_at=now_iso,
                )
                updated_count += 1
            conn.commit()
    except Exception:
        return 0
    return updated_count


def list_job_observations(job_id: str) -> list[dict[str, Any]]:
    if not engine_available():
        return []
    try:
        with sqlite3.connect(_wa.DB_PATH) as conn:
            rows = conn.execute(
                "SELECT titulo, tipo, severidad, ubicacion, descripcion, recomendacion, "
                "COALESCE(elemento,''), COALESCE(memoria_calculo,''), "
                "COALESCE(plano_cad,''), COALESCE(estado_obs,'') "
                "FROM observaciones WHERE sesion_id=? ORDER BY id",
                (job_id,),
            ).fetchall()
    except Exception:
        return []
    return [
        {
            "titulo_ia": row[0],
            "tipo": row[1],
            "severidad": row[2],
            "ubicacion": row[3],
            "resumen_ia": row[4],
            "recomendacion_ia": row[5],
            "elemento": row[6],
            "memoria_calculo": row[7],
            "plano_cad": row[8],
            "estado_obs": row[9],
        }
        for row in rows
    ]


def list_job_stages(job_id: str) -> list[dict[str, Any]]:
    try:
        from app_api.services.jobs_repository import list_job_stages as _list_job_stages

        return _list_job_stages(job_id) or []
    except Exception:
        return []


def list_job_llm_runs(job_id: str, stage_name: str | None = None) -> list[dict[str, Any]]:
    try:
        from app_api.services.llm_runs_repository import list_llm_runs as _list_llm_runs

        return _list_llm_runs(job_id, stage_name=stage_name) or []
    except Exception:
        return []


def list_job_events(job_id: str) -> list[dict[str, Any]]:
    try:
        from app_api.services.jobs_repository import list_job_events as _list_job_events

        return _list_job_events(job_id) or []
    except Exception:
        return []


def get_job_stage_baselines(job_id: str) -> list[dict[str, Any]]:
    try:
        from app_api.services.jobs_repository import get_job_stage_baselines as _get_job_stage_baselines

        return _get_job_stage_baselines(job_id) or []
    except Exception:
        return []


def list_job_artifacts(job_id: str, artifact_type: str | None = None) -> list[dict[str, Any]]:
    try:
        from app_api.services.artifacts_repository import list_job_artifacts as _list_job_artifacts

        return _list_job_artifacts(job_id, artifact_type=artifact_type) or []
    except Exception:
        return []


def list_job_feedback(job_id: str) -> list[dict[str, Any]]:
    try:
        from app_api.services.feedback_repository import list_feedback as _list_feedback

        return _list_feedback(job_id) or []
    except Exception:
        return []


def create_job_feedback(
    job_id: str,
    stage_name: str,
    reviewer_user: str,
    accepted: bool,
    score: float | None = None,
    notes: str | None = None,
) -> dict[str, Any]:
    try:
        from app_api.services.feedback_repository import create_feedback as _create_feedback

        return _create_feedback(
            job_id=job_id,
            stage_name=stage_name,
            reviewer_user=reviewer_user,
            accepted=accepted,
            score=score,
            notes=notes,
        )
    except Exception as exc:
        return {"error": str(exc)}


def get_pipeline_queue_health() -> dict[str, Any]:
    try:
        from app_api.services.queue_backend import queue_health as _queue_health

        return _queue_health()
    except Exception as exc:
        return {
            "available": False,
            "backend": "redis",
            "redis_url": "",
            "error": str(exc),
        }


def list_sessions(
    project_name: str | None = None,
    status: str | None = None,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    platform_rows = list_platform_history(project_name=project_name, status=status, limit=limit or 100)
    if platform_rows:
        return platform_rows
    if not engine_available():
        return []
    query = (
        "SELECT id, nombre, archivo_plano, archivo_memoria, estado, fecha_inicio, "
        "total_obs, ruta_plano, ruta_memoria, COALESCE(ultima_actividad, fecha_inicio) "
        "FROM sesiones"
    )
    conditions = []
    params: list[Any] = []
    if project_name:
        conditions.append("nombre = ?")
        params.append(project_name)
    if status:
        conditions.append("estado = ?")
        params.append(status)
    if conditions:
        query += " WHERE " + " AND ".join(conditions)
    query += " ORDER BY fecha_inicio DESC"
    if limit:
        query += " LIMIT ?"
        params.append(limit)

    try:
        with sqlite3.connect(_wa.DB_PATH) as conn:
            rows = conn.execute(query, params).fetchall()
    except Exception:
        return []
    return [
        {
            "id": row[0],
            "nombre": row[1],
            "archivo_plano": row[2],
            "archivo_memoria": row[3],
            "estado": row[4],
            "fecha_inicio": row[5],
            "total_obs": row[6] or 0,
            "puede_reanalizar": bool(row[7] or row[8]),
            "ultima_actividad": row[9],
        }
        for row in rows
    ]


def retry_analysis_job(job_id: str, python_executable: str | None = None) -> dict[str, Any]:
    platform_context = get_platform_job_context(job_id)
    if platform_context:
        latest_memory = next(
            (Path(item["stored_path"]) for item in platform_context["files"] if item["file_kind"] == "memory"),
            None,
        )
        latest_plan = next(
            (Path(item["stored_path"]) for item in platform_context["files"] if item["file_kind"] == "plan"),
            None,
        )
        return start_analysis_job(
            platform_context["project_name"],
            latest_memory,
            latest_plan,
            project_id=platform_context["project_id"],
            block_name=platform_context["block_name"],
            model_name="",
            rapid_mode=False,
            python_executable=python_executable,
        )
    if not engine_available():
        return {"error": "Motor IA no disponible"}
    try:
        with sqlite3.connect(_wa.DB_PATH) as conn:
            row = conn.execute(
                "SELECT nombre, ruta_plano, ruta_memoria, modelo FROM sesiones WHERE id=?",
                (job_id,),
            ).fetchone()
    except Exception as exc:
        return {"error": f"No se pudo leer la sesión: {exc}"}

    if not row:
        return {"error": "Sesión no encontrada"}

    name, plan_json, memory_json, model_name = row
    plan_paths = json.loads(plan_json or "[]")
    memory_paths = json.loads(memory_json or "[]")
    missing = [path for path in plan_paths + memory_paths if path and not Path(path).exists()]
    if missing:
        return {
            "error": "Archivos no encontrados: " + ", ".join(Path(path).name for path in missing),
        }

    new_job_id = str(uuid.uuid4())
    safe_name = "Re_" + "".join(c for c in (name or "") if c.isalnum() or c in " _-").strip().replace(" ", "_")[:40]
    with sqlite3.connect(_wa.DB_PATH) as conn:
        conn.execute(
            """INSERT INTO sesiones (id, nombre, archivo_plano, archivo_memoria,
                   ruta_plano, ruta_memoria, estado, fecha_inicio, modelo)
               VALUES (?, ?, ?, ?, ?, ?, 'procesando', ?, ?)""",
            (
                new_job_id,
                safe_name,
                ", ".join(Path(path).name for path in plan_paths) or "—",
                ", ".join(Path(path).name for path in memory_paths) or "—",
                json.dumps(plan_paths),
                json.dumps(memory_paths),
                datetime.now().isoformat(),
                model_name or "",
            ),
        )
        conn.commit()

    _wa.jobs[new_job_id] = {
        "estado": "procesando",
        "progreso": 5,
        "log": f"Re-análisis de '{name}'.\n",
        "estado_texto": "Iniciando re-análisis...",
        "observaciones": [],
        "background": True,
    }
    command = [
        python_executable or sys.executable,
        "-m",
        "luna.background_worker",
        new_job_id,
        safe_name,
        json.dumps(plan_paths),
        json.dumps(memory_paths),
        model_name or "",
        "0",
    ]
    popen_kwargs: dict[str, Any] = {
        "cwd": str(REPO_DIR),
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
    }
    if os.name == "nt":
        popen_kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    try:
        subprocess.Popen(command, **popen_kwargs)
    except Exception as exc:
        return {"error": f"No se pudo iniciar el re-análisis: {exc}"}
    return {"job_id": new_job_id}


def cancel_analysis_job(job_id: str) -> dict[str, Any]:
    platform_cancel = _cancel_platform_job(job_id)
    if platform_cancel is not None:
        return platform_cancel
    if not engine_available():
        return {"error": "Motor IA no disponible"}
    try:
        with sqlite3.connect(_wa.DB_PATH) as conn:
            conn.execute(
                "UPDATE sesiones SET estado='error', fecha_fin=?, estado_texto='Cancelado por el usuario' WHERE id=?",
                (datetime.now().isoformat(), job_id),
            )
            conn.commit()
    except Exception as exc:
        return {"error": f"No se pudo cancelar el análisis: {exc}"}
    sync_platform_job(
        job_id,
        legacy_status="error",
        progress_total=0,
        status_text="Cancelado por el usuario",
        error_text="Cancelado por el usuario",
        finished_at=datetime.now().isoformat(),
    )
    return {"status": "cancelled"}


def get_job_evidences(job_id: str) -> list[dict[str, str]]:
    if not engine_available():
        return []
    return _wa.get_session_evidences(job_id)


def get_job_report_bytes(job_id: str) -> bytes | None:
    if not engine_available():
        return None
    payload = _wa.generar_word_bytes(job_id)
    if payload:
        output_dir = _job_storage_dir(job_id) / "outputs"
        output_dir.mkdir(parents=True, exist_ok=True)
        report_path = output_dir / f"Informe_{job_id}.docx"
        report_path.write_bytes(payload)
        persist_report_artifact(job_id, report_path)
    return payload
