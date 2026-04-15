from __future__ import annotations

import hashlib
from datetime import datetime
from pathlib import Path

from app_api.core.db import get_db_connection
from app_api.services.artifacts_repository import upsert_artifact
from app_api.services.blocks_repository import create_block
from app_api.services.files_repository import list_block_files, register_file
from app_api.services.jobs_repository import append_event, create_job, get_job
from app_api.services.projects_repository import create_project, get_project
from app_api.services.schema import apply_platform_schema
from domain.enums import (
    JOB_STATUS_CANCELLED,
    JOB_STATUS_COMPLETED,
    JOB_STATUS_FAILED,
    JOB_STATUS_RUNNING,
    STAGE_FINAL_REPORT,
    STAGE_STATUS_COMPLETED,
    STAGE_STATUS_FAILED,
    STAGE_STATUS_PENDING,
    STAGE_STATUS_RUNNING,
)


_PLATFORM_READY = False

_LEGACY_STAGE_RANGES: list[tuple[str, int, int]] = [
    ("memory_extract", 0, 10),
    ("memory_review", 10, 28),
    ("plan_extract", 28, 40),
    ("plan_review", 40, 55),
    ("compare_review", 55, 84),
    ("quality_gate", 84, 94),
    ("final_report", 94, 100),
]


def _ensure_platform_ready() -> bool:
    global _PLATFORM_READY
    if _PLATFORM_READY:
        return True
    try:
        apply_platform_schema()
    except Exception:
        return False
    _PLATFORM_READY = True
    return True


def _sha1_file(path: Path) -> str:
    digest = hashlib.sha1()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _mime_for_path(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix == ".docx":
        return "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    if suffix == ".pdf":
        return "application/pdf"
    if suffix == ".json":
        return "application/json"
    if suffix == ".png":
        return "image/png"
    if suffix in {".jpg", ".jpeg"}:
        return "image/jpeg"
    return "application/octet-stream"


def _ensure_registered_file(block_id: int, file_kind: str, file_path: Path) -> dict | None:
    if not file_path or not file_path.exists():
        return None
    existing = next(
        (
            row
            for row in list_block_files(block_id)
            if row["file_kind"] == file_kind and str(row["stored_path"]) == str(file_path)
        ),
        None,
    )
    if existing:
        return existing
    return register_file(
        block_id=block_id,
        file_kind=file_kind,
        original_name=file_path.name,
        stored_path=str(file_path),
        mime_type=_mime_for_path(file_path),
        checksum=_sha1_file(file_path),
        size_bytes=file_path.stat().st_size,
    )


def ensure_platform_job(
    *,
    job_id: str,
    project_name: str,
    project_id: int | None,
    block_name: str | None,
    requested_by: str | None,
    word_path: Path | None,
    cad_path: Path | None,
    archived_word_path: Path | None = None,
    archived_cad_path: Path | None = None,
    model_name: str = "",
    rapid_mode: bool = False,
    selected_review_json_paths: dict[str, Path | None] | None = None,
    selected_review_run_ids: dict[str, str] | None = None,
) -> dict | None:
    if not _ensure_platform_ready():
        return None

    project = get_project(project_id) if project_id else None
    if not project:
        project = create_project(project_name)

    block = create_block(project["id"], (block_name or "").strip() or "General", created_by=requested_by)

    if word_path and word_path.exists():
        _ensure_registered_file(block["id"], "memory", word_path)
    if cad_path and cad_path.exists():
        _ensure_registered_file(block["id"], "plan", cad_path)

    existing = get_job(job_id)
    if existing:
        return existing

    job = create_job(
        project_id=project["id"],
        block_id=block["id"],
        requested_by=requested_by,
        job_type="full_review" if word_path and cad_path else ("memory_review" if word_path else "plan_review"),
        job_id=job_id,
    )
    append_event(
        job_id,
        None,
        "info",
        "Job legado enlazado al pipeline PostgreSQL.",
        {
            "project_name": project_name,
            "block_name": block["name"],
            "requested_by": requested_by,
            "model_name": model_name,
            "rapid_mode": bool(rapid_mode),
            "selected_review_run_ids": selected_review_run_ids or {},
        },
    )

    for stage_name, artifact_type, artifact_path in [
        ("memory_extract", "input_memory_original", word_path),
        ("plan_extract", "input_plan_original", cad_path),
        ("memory_extract", "input_memory_archived", archived_word_path),
        ("plan_extract", "input_plan_archived", archived_cad_path),
    ]:
        if artifact_path and artifact_path.exists():
            upsert_artifact(
                job_id=job_id,
                block_id=block["id"],
                stage_name=stage_name,
                artifact_type=artifact_type,
                path=str(artifact_path),
                mime_type=_mime_for_path(artifact_path),
                checksum=_sha1_file(artifact_path),
                size_bytes=artifact_path.stat().st_size,
                meta_json={"source": "legacy-analysis-service"},
            )

    selected_review_json_paths = selected_review_json_paths or {}
    selected_review_run_ids = selected_review_run_ids or {}
    for kind, artifact_path in selected_review_json_paths.items():
        if not artifact_path or not artifact_path.exists():
            continue
        artifact_type = "selected_memory_review_json" if kind == "word" else "selected_plan_review_json"
        upsert_artifact(
            job_id=job_id,
            block_id=block["id"],
            stage_name="compare_review",
            artifact_type=artifact_type,
            path=str(artifact_path),
            mime_type=_mime_for_path(artifact_path),
            checksum=_sha1_file(artifact_path),
            size_bytes=artifact_path.stat().st_size,
            meta_json={
                "source": "selected-review-history",
                "kind": kind,
                "run_id": str(selected_review_run_ids.get(kind) or ""),
            },
        )
    return job


def _map_platform_status(legacy_status: str, progress_total: int) -> str:
    normalized = str(legacy_status or "").strip().lower()
    if normalized == "completado":
        return JOB_STATUS_COMPLETED
    if normalized == "error":
        return JOB_STATUS_FAILED
    if normalized == "cancelado":
        return JOB_STATUS_CANCELLED
    if progress_total > 0:
        return JOB_STATUS_RUNNING
    return JOB_STATUS_RUNNING


def _current_stage_snapshot(progress_total: int, final_status: str) -> list[dict[str, object]]:
    progress_total = max(0, min(100, int(progress_total or 0)))
    if final_status == JOB_STATUS_COMPLETED:
        return [{"stage_name": name, "status": STAGE_STATUS_COMPLETED, "progress": 100} for name, _, _ in _LEGACY_STAGE_RANGES]

    current_index = 0
    for index, (_, _, end) in enumerate(_LEGACY_STAGE_RANGES):
        if progress_total < end:
            current_index = index
            break
        current_index = index

    rows: list[dict[str, object]] = []
    for index, (stage_name, start, end) in enumerate(_LEGACY_STAGE_RANGES):
        if index < current_index:
            rows.append({"stage_name": stage_name, "status": STAGE_STATUS_COMPLETED, "progress": 100})
            continue
        if index > current_index:
            rows.append({"stage_name": stage_name, "status": STAGE_STATUS_PENDING, "progress": 0})
            continue

        span = max(1, end - start)
        local_progress = max(1, min(100, round(((progress_total - start) * 100) / span)))
        if final_status in {JOB_STATUS_FAILED, JOB_STATUS_CANCELLED}:
            rows.append({"stage_name": stage_name, "status": STAGE_STATUS_FAILED, "progress": local_progress})
        else:
            rows.append({"stage_name": stage_name, "status": STAGE_STATUS_RUNNING, "progress": local_progress})
    return rows


def sync_platform_job(
    job_id: str,
    *,
    legacy_status: str,
    progress_total: int,
    status_text: str = "",
    error_text: str = "",
    started_at: str | None = None,
    finished_at: str | None = None,
    observations_count: int = 0,
    log_text: str = "",
    evidence_items: list[dict] | None = None,
) -> dict | None:
    if not _ensure_platform_ready():
        return None

    job = get_job(job_id)
    if not job:
        return None

    platform_status = _map_platform_status(legacy_status, progress_total)
    stage_rows = _current_stage_snapshot(progress_total, platform_status)
    current_stage = next(
        (row["stage_name"] for row in stage_rows if row["status"] in {STAGE_STATUS_RUNNING, STAGE_STATUS_FAILED}),
        STAGE_FINAL_REPORT if platform_status == JOB_STATUS_COMPLETED else None,
    )

    started_dt = datetime.fromisoformat(started_at) if started_at else None
    finished_dt = datetime.fromisoformat(finished_at) if finished_at else None

    with get_db_connection() as conn:
        with conn.cursor() as cur:
            for row in stage_rows:
                stage_status = str(row["status"])
                stage_progress = int(row["progress"])
                cur.execute(
                    """
                    UPDATE analysis_job_stages
                    SET status = %s,
                        progress = %s,
                        started_at = CASE
                            WHEN %s <> 'pending' THEN COALESCE(started_at, %s)
                            ELSE started_at
                        END,
                        finished_at = CASE
                            WHEN %s IN ('completed', 'failed') THEN COALESCE(finished_at, %s)
                            ELSE finished_at
                        END,
                        log_text = CASE
                            WHEN %s <> '' THEN %s
                            ELSE log_text
                        END
                    WHERE job_id = %s AND stage_name = %s;
                    """,
                    (
                        stage_status,
                        stage_progress,
                        stage_status,
                        started_dt,
                        stage_status,
                        finished_dt,
                        log_text,
                        log_text,
                        str(job_id),
                        row["stage_name"],
                    ),
                )

            cur.execute(
                """
                UPDATE analysis_jobs
                SET status = %s,
                    current_stage = %s,
                    progress_total = %s,
                    error_text = %s,
                    started_at = COALESCE(started_at, %s),
                    finished_at = COALESCE(%s, finished_at)
                WHERE id = %s;
                """,
                (
                    platform_status,
                    current_stage,
                    max(0, min(100, int(progress_total or 0))),
                    error_text or status_text or None,
                    started_dt,
                    finished_dt,
                    str(job_id),
                ),
            )
            cur.execute(
                """
                UPDATE analysis_blocks
                SET status = %s, updated_at = now()
                WHERE id = %s;
                """,
                (
                    "completed"
                    if platform_status == JOB_STATUS_COMPLETED
                    else ("error" if platform_status in {JOB_STATUS_FAILED, JOB_STATUS_CANCELLED} else "running"),
                    job["block_id"],
                ),
            )
        conn.commit()

    if status_text:
        should_append = True
        with get_db_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT message
                    FROM analysis_events
                    WHERE job_id = %s
                    ORDER BY created_at DESC, id DESC
                    LIMIT 1;
                    """,
                    (str(job_id),),
                )
                last_row = cur.fetchone()
                if last_row and last_row.get("message") == status_text:
                    should_append = False
        if should_append:
            append_event(
                job_id,
                str(current_stage) if current_stage else None,
                "info" if platform_status not in {JOB_STATUS_FAILED, JOB_STATUS_CANCELLED} else "error",
                status_text,
                {"progress_total": progress_total, "observations_count": observations_count},
            )

    _sync_output_artifacts(job_id, job["block_id"], evidence_items or [], observations_count)
    return get_job(job_id)


def _sync_output_artifacts(job_id: str, block_id: int, evidence_items: list[dict], observations_count: int) -> None:
    job_root = Path(__file__).resolve().parents[1] / "data" / "jobs" / str(job_id)
    outputs_dir = job_root / "outputs"
    for artifact_type, filename in [
        ("observations_json", "observaciones.json"),
        ("session_snapshot", "session_snapshot.json"),
        ("report_docx", f"Informe_{job_id}.docx"),
    ]:
        path = outputs_dir / filename
        if path.exists():
            upsert_artifact(
                job_id=job_id,
                block_id=block_id,
                stage_name=STAGE_FINAL_REPORT,
                artifact_type=artifact_type,
                path=str(path),
                mime_type=_mime_for_path(path),
                checksum=_sha1_file(path),
                size_bytes=path.stat().st_size,
                meta_json={"observations_count": observations_count},
            )

    for evidence in evidence_items:
        path = Path(str(evidence.get("path") or ""))
        if not path.exists():
            continue
        upsert_artifact(
            job_id=job_id,
            block_id=block_id,
            stage_name="compare_review",
            artifact_type="evidence_image",
            path=str(path),
            mime_type=_mime_for_path(path),
            checksum=_sha1_file(path),
            size_bytes=path.stat().st_size,
            meta_json={
                "label": evidence.get("label") or "",
                "kind": evidence.get("kind") or "",
            },
        )


def list_platform_history(project_name: str | None = None, status: str | None = None, limit: int = 100) -> list[dict]:
    if not _ensure_platform_ready():
        return []

    status_map = {
        "procesando": JOB_STATUS_RUNNING,
        "completado": JOB_STATUS_COMPLETED,
        "error": JOB_STATUS_FAILED,
    }
    conditions = []
    params: list[object] = []
    if project_name:
        conditions.append("lower(p.nombre) = lower(%s)")
        params.append(project_name)
    if status:
        conditions.append("j.status = %s")
        params.append(status_map.get(status, status))
    where_sql = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    params.append(limit)

    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT
                    j.id,
                    p.nombre AS project_name,
                    b.name AS block_name,
                    j.status,
                    j.created_at,
                    j.started_at,
                    j.finished_at,
                    COALESCE(obs_artifact.meta_json->>'observations_count', '0') AS observations_count,
                    memory_file.original_name AS archivo_memoria,
                    plan_file.original_name AS archivo_plano
                FROM analysis_jobs j
                JOIN proyectos p ON p.id = j.project_id
                JOIN analysis_blocks b ON b.id = j.block_id
                LEFT JOIN LATERAL (
                    SELECT original_name
                    FROM analysis_files
                    WHERE block_id = b.id AND file_kind = 'memory'
                    ORDER BY created_at DESC, id DESC
                    LIMIT 1
                ) AS memory_file ON TRUE
                LEFT JOIN LATERAL (
                    SELECT original_name
                    FROM analysis_files
                    WHERE block_id = b.id AND file_kind = 'plan'
                    ORDER BY created_at DESC, id DESC
                    LIMIT 1
                ) AS plan_file ON TRUE
                LEFT JOIN LATERAL (
                    SELECT meta_json
                    FROM analysis_artifacts
                    WHERE job_id = j.id AND artifact_type = 'observations_json'
                    ORDER BY created_at DESC, id DESC
                    LIMIT 1
                ) AS obs_artifact ON TRUE
                {where_sql}
                ORDER BY j.created_at DESC
                LIMIT %s;
                """,
                params,
            )
            rows = cur.fetchall()

    items = []
    for row in rows:
        legacy_status = {
            JOB_STATUS_RUNNING: "procesando",
            JOB_STATUS_COMPLETED: "completado",
            JOB_STATUS_FAILED: "error",
            JOB_STATUS_CANCELLED: "error",
        }.get(row["status"], "procesando")
        items.append(
            {
                "id": row["id"],
                "nombre": f"{row['project_name']} - {row['block_name']}",
                "archivo_plano": row.get("archivo_plano") or "-",
                "archivo_memoria": row.get("archivo_memoria") or "-",
                "estado": legacy_status,
                "fecha_inicio": row.get("started_at") or row.get("created_at"),
                "total_obs": int(row.get("observations_count") or 0),
                "puede_reanalizar": True,
                "ultima_actividad": row.get("finished_at") or row.get("started_at") or row.get("created_at"),
            }
        )
    return items


def get_platform_job_context(job_id: str) -> dict | None:
    if not _ensure_platform_ready():
        return None
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    j.id,
                    j.project_id,
                    j.block_id,
                    p.nombre AS project_name,
                    b.name AS block_name
                FROM analysis_jobs j
                JOIN proyectos p ON p.id = j.project_id
                JOIN analysis_blocks b ON b.id = j.block_id
                WHERE j.id = %s;
                """,
                (str(job_id),),
            )
            row = cur.fetchone()
            if not row:
                return None
            cur.execute(
                """
                SELECT file_kind, stored_path, original_name, created_at
                FROM analysis_files
                WHERE block_id = %s
                ORDER BY created_at DESC, id DESC;
                """,
                (row["block_id"],),
            )
            row["files"] = cur.fetchall()
    return row


def persist_report_artifact(job_id: str, report_path: Path) -> None:
    if not _ensure_platform_ready():
        return
    job = get_job(job_id)
    if not job or not report_path.exists():
        return
    upsert_artifact(
        job_id=job_id,
        block_id=job["block_id"],
        stage_name=STAGE_FINAL_REPORT,
        artifact_type="report_docx",
        path=str(report_path),
        mime_type=_mime_for_path(report_path),
        checksum=_sha1_file(report_path),
        size_bytes=report_path.stat().st_size,
        meta_json={"source": "generated_on_demand"},
    )
