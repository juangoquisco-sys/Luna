from __future__ import annotations

import inspect
import json
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from app_api.core.settings import get_settings
from app_api.services.artifacts_repository import list_job_artifacts
from app_api.services.blocks_repository import get_block
from app_api.services.files_repository import list_block_files
from app_api.services.llm_runs_repository import create_llm_run
from app_api.services.projects_repository import get_project
from app_api.services.training_repository import create_training_example
from domain.model_routing import policy_for_stage
from luna.compare_context import (
    build_fallback_compare_observations as _build_context_compare_observations,
    merge_compare_observations,
)
from luna.compare_review_runtime import run_compare_review
from luna.document_review_runtime import run_document_review
from luna.memory_anchor_runtime import extract_memory_anchors
from luna.plan_vector_runtime import extract_plan_details
from luna.report_runtime import generate_report_docx_bytes


ProgressCallback = Callable[[int, str | None], None]


@dataclass(frozen=True)
class GeneratedArtifact:
    artifact_type: str
    path: Path
    mime_type: str
    meta_json: dict[str, object]


@dataclass(frozen=True)
class StageExecutionResult:
    message: str
    artifacts: list[GeneratedArtifact]


def _stage_dir(job_id: str, stage_name: str) -> Path:
    settings = get_settings()
    path = settings.data_dir / "platform_jobs" / job_id / stage_name
    path.mkdir(parents=True, exist_ok=True)
    return path


def _write_json(job_id: str, stage_name: str, filename: str, payload: dict[str, object]) -> Path:
    target = _stage_dir(job_id, stage_name) / filename
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return target


def _write_markdown(job_id: str, stage_name: str, filename: str, content: str) -> Path:
    target = _stage_dir(job_id, stage_name) / filename
    target.write_text(content, encoding="utf-8")
    return target


def _write_bytes(job_id: str, stage_name: str, filename: str, payload: bytes) -> Path:
    target = _stage_dir(job_id, stage_name) / filename
    target.write_bytes(payload)
    return target


def _latest_files(block_id: int, file_kind: str) -> list[dict]:
    return [row for row in list_block_files(block_id) if row["file_kind"] == file_kind]


def _load_latest_artifact_json(job_id: str, artifact_type: str) -> dict[str, object]:
    rows = list_job_artifacts(job_id, artifact_type=artifact_type)
    if not rows:
        raise ValueError(f"No existe artefacto previo requerido: {artifact_type}.")
    path = Path(rows[0]["path"])
    return json.loads(path.read_text(encoding="utf-8"))


def _load_optional_artifact_json(job_id: str, artifact_type: str) -> dict[str, object]:
    rows = list_job_artifacts(job_id, artifact_type=artifact_type)
    if not rows:
        return {}
    path = Path(rows[0]["path"])
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _collect_reading_evidence(review_payload: dict[str, Any], source_kind: str) -> list[dict[str, Any]]:
    evidence_rows: list[dict[str, Any]] = []
    for review in list(review_payload.get("reviews", [])):
        reading_evidence = review.get("reading_evidence") or {}
        clips = list(reading_evidence.get("snippets") or review.get("reading_clips") or [])
        normalized_clips = []
        for clip in clips[:6]:
            source = str(clip.get("source") or "").strip()
            text = str(clip.get("text") or "").strip()
            if not text:
                continue
            normalized_clips.append({"source": source or "Fragmento", "text": text})
        if not normalized_clips:
            continue
        evidence_rows.append(
            {
                "source_kind": source_kind,
                "source_file": str(review.get("source_file") or review.get("name") or "").strip(),
                "method": str(reading_evidence.get("method") or "").strip(),
                "chars": int(reading_evidence.get("chars") or review.get("chars") or 0),
                "snippets": normalized_clips,
            }
        )
    return evidence_rows


def _reading_evidence_markdown_lines(reading_evidences: list[dict[str, Any]]) -> list[str]:
    lines: list[str] = []
    for item in reading_evidences[:6]:
        clips = []
        for clip in list(item.get("snippets") or [])[:2]:
            source = str(clip.get("source") or "Fragmento").strip()
            text = str(clip.get("text") or "").strip()
            if text:
                clips.append(f"{source}: {text}")
        clip_text = "; ".join(clips) if clips else "sin recortes visibles"
        lines.append(
            f"- [{str(item.get('source_kind') or '').upper()}] {item.get('source_file') or '-'} | "
            f"metodo: {item.get('method') or '-'} | {clip_text}"
        )
    return lines


def _policy(stage_name: str) -> dict[str, str]:
    policy = policy_for_stage(stage_name)
    return {
        "provider": policy.provider,
        "model_name": policy.model_name,
        "purpose": policy.purpose,
    }


def _normalize_key(value: object) -> str:
    return "".join(ch.lower() for ch in str(value or "") if ch.isalnum())


def _clip_text(value: object, limit: int = 12000) -> str:
    text = str(value or "")
    return text[:limit]


def _auto_capture_training_enabled() -> bool:
    return (os.getenv("LUNA_AUTO_CAPTURE_TRAINING", "0") or "0").strip().lower() in {"1", "true", "yes", "on"}


def _build_llm_trace_recorder(job_id: str, stage_name: str):
    def recorder(payload: dict[str, Any]) -> None:
        try:
            create_llm_run(
                job_id=job_id,
                stage_name=stage_name,
                provider=str(payload.get("provider") or ""),
                model_name=str(payload.get("model_name") or ""),
                prompt_version=str(payload.get("prompt_version") or ""),
                input_tokens=int(payload.get("input_tokens") or 0) or None,
                output_tokens=int(payload.get("output_tokens") or 0) or None,
                latency_ms=int(payload.get("latency_ms") or 0) or None,
                status=str(payload.get("status") or "completed"),
            )
            if _auto_capture_training_enabled() and str(payload.get("status") or "") == "completed":
                create_training_example(
                    source_job_id=job_id,
                    stage_name=stage_name,
                    input_text=_clip_text(payload.get("prompt_text"), limit=16000),
                    retrieved_context=_clip_text(payload.get("source_label") or payload.get("pairing_element") or payload.get("section_title"), limit=1000),
                    model_output=_clip_text(payload.get("response_text"), limit=16000),
                    corrected_output=None,
                    label_quality="unreviewed",
                    approved_for_training=False,
                )
        except Exception:
            pass

    return recorder


def _review_stage(
    job: dict,
    report: ProgressCallback,
    *,
    stage_name: str,
    file_kind: str,
    source_prefix: str,
    progress_loading_message: str,
    progress_running_message: str,
    complete_message: str,
) -> StageExecutionResult:
    report(10, progress_loading_message)
    stage_policy = _policy(stage_name)
    requested_model_name = str(stage_policy.get("model_name") or "").strip() or None
    requested_provider = str(stage_policy.get("provider") or "").strip() or None
    files = _latest_files(job["block_id"], file_kind)
    if not files:
        raise ValueError(f"El bloque no tiene archivos de tipo {file_kind} registrados.")

    reviews: list[dict[str, Any]] = []
    combined_observations: list[dict[str, Any]] = []
    artifacts: list[GeneratedArtifact] = []
    total_files = len(files)

    for index, file_row in enumerate(files, start=1):
        source_path = Path(file_row["stored_path"])
        progress_start = 18 + int(((index - 1) / total_files) * 55)
        progress_end = 28 + int((index / total_files) * 55)
        report(progress_start, f"{progress_running_message}: {file_row['original_name']}")

        review = run_document_review(
            source_path,
            f"{source_prefix}: {file_row['original_name']}",
            nombre=source_path.stem,
            modelo=requested_model_name,
            proveedor=requested_provider,
            modo_rapido=False,
            llm_trace_callback=_build_llm_trace_recorder(str(job["id"]), stage_name),
        )
        review_copy = {key: value for key, value in review.items() if key != "marked_docx_bytes"}
        review_copy["source_file"] = file_row["original_name"]
        review_copy["file_kind"] = file_kind

        for observation in review_copy.get("observations", []):
            observation["source_file"] = file_row["original_name"]
            observation["source_kind"] = file_kind
            combined_observations.append(observation)

        reviews.append(review_copy)

        marked_docx_bytes = review.get("marked_docx_bytes")
        marked_docx_name = str(review.get("marked_docx_name") or "").strip()
        if marked_docx_bytes and marked_docx_name:
            docx_path = _write_bytes(str(job["id"]), stage_name, marked_docx_name, marked_docx_bytes)
            artifacts.append(
                GeneratedArtifact(
                    artifact_type=f"{stage_name}_docx",
                    path=docx_path,
                    mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    meta_json={"source_file": file_row["original_name"]},
                )
            )

        report(progress_end, f"{progress_running_message}: {file_row['original_name']} listo")

    effective_models = sorted(
        {
            str(item.get("resolved_model_name") or item.get("model") or "").strip()
            for item in reviews
            if str(item.get("resolved_model_name") or item.get("model") or "").strip()
        }
    )
    effective_providers = sorted(
        {
            str(item.get("provider") or requested_provider or "").strip()
            for item in reviews
            if str(item.get("provider") or requested_provider or "").strip()
        }
    )

    payload = {
        "job_id": str(job["id"]),
        "block_id": job["block_id"],
        "stage_name": stage_name,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "model_policy": stage_policy,
        "effective_model_name": effective_models[0] if len(effective_models) == 1 else "",
        "effective_provider": effective_providers[0] if len(effective_providers) == 1 else "",
        "effective_models": effective_models,
        "effective_providers": effective_providers,
        "scope": f"revision_independiente_{file_kind}",
        "input_files_count": len(files),
        "reviews": reviews,
        "observations": combined_observations,
        "summary": f"{complete_message} sobre {len(files)} archivo(s).",
    }
    json_path = _write_json(str(job["id"]), stage_name, f"{stage_name}.json", payload)
    artifacts.insert(
        0,
        GeneratedArtifact(
            artifact_type=f"{stage_name}_json",
            path=json_path,
            mime_type="application/json",
            meta_json={"files_count": len(files), "observations_count": len(combined_observations)},
        ),
    )

    report(92, f"{complete_message} almacenada")
    return StageExecutionResult(
        message=f"{complete_message} completada con {len(combined_observations)} observacion(es).",
        artifacts=artifacts,
    )


def _build_fallback_compare_observations(memory_review: dict[str, Any], plan_review: dict[str, Any]) -> list[dict[str, Any]]:
    return _build_context_compare_observations(memory_review, plan_review)


def _memory_extract(job: dict, report: ProgressCallback) -> StageExecutionResult:
    report(10, "Leyendo archivos de memoria registrados.")
    files = _latest_files(job["block_id"], "memory")
    if not files:
        raise ValueError("El bloque no tiene archivos de memoria registrados.")
    report(45, "Construyendo anchors estructurados de memoria.")
    reviews: list[dict[str, Any]] = []
    anchors: list[dict[str, Any]] = []
    for file_row in files:
        source_path = Path(file_row["stored_path"])
        if source_path.suffix.lower() != ".docx":
            raise ValueError("La compatibilizacion VLM v1 exige memoria en formato .docx.")
        review = extract_memory_anchors(source_path)
        if review.get("error"):
            raise ValueError(str(review["error"]))
        review["source_file"] = file_row["original_name"]
        reviews.append(review)
        anchors.extend(list(review.get("anchors", [])))
    payload = {
        "job_id": str(job["id"]),
        "block_id": job["block_id"],
        "stage_name": "memory_extract",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "model_policy": _policy("memory_extract"),
        "reviews": reviews,
        "anchors": anchors,
        "anchors_count": len(anchors),
        "memory_files": [
            {
                "id": row["id"],
                "original_name": row["original_name"],
                "stored_path": row["stored_path"],
                "mime_type": row["mime_type"],
                "size_bytes": row["size_bytes"],
            }
            for row in files
        ],
    }
    path = _write_json(str(job["id"]), "memory_extract", "memory_extract.json", payload)
    report(85, "Memoria indexada y lista para pairing.")
    return StageExecutionResult(
        message=f"Extraccion de memoria completada con {len(anchors)} anchor(s).",
        artifacts=[
            GeneratedArtifact(
                artifact_type="memory_extract_json",
                path=path,
                mime_type="application/json",
                meta_json={"files_count": len(files), "anchors_count": len(anchors)},
            )
        ],
    )


def _memory_review(job: dict, report: ProgressCallback) -> StageExecutionResult:
    return _review_stage(
        job,
        report,
        stage_name="memory_review",
        file_kind="memory",
        source_prefix="MEMORIA",
        progress_loading_message="Cargando contexto de memoria extraida.",
        progress_running_message="Revisando memoria",
        complete_message="Revision tecnica de memoria",
    )


def _plan_extract(job: dict, report: ProgressCallback) -> StageExecutionResult:
    report(10, "Leyendo archivos de plano registrados.")
    files = _latest_files(job["block_id"], "plan")
    if not files:
        raise ValueError("El bloque no tiene archivos de plano registrados.")
    report(45, "Construyendo indice vectorial de detalles de plano.")
    reviews: list[dict[str, Any]] = []
    details: list[dict[str, Any]] = []
    for file_row in files:
        source_path = Path(file_row["stored_path"])
        if source_path.suffix.lower() != ".pdf":
            raise ValueError("La compatibilizacion VLM v1 exige planos en PDF vectorial.")
        review = extract_plan_details(source_path)
        if review.get("error"):
            raise ValueError(str(review["error"]))
        review["source_file"] = file_row["original_name"]
        reviews.append(review)
        details.extend(list(review.get("details", [])))
    payload = {
        "job_id": str(job["id"]),
        "block_id": job["block_id"],
        "stage_name": "plan_extract",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "model_policy": _policy("plan_extract"),
        "reviews": reviews,
        "details": details,
        "details_count": len(details),
        "plan_files": [
            {
                "id": row["id"],
                "original_name": row["original_name"],
                "stored_path": row["stored_path"],
                "mime_type": row["mime_type"],
                "size_bytes": row["size_bytes"],
            }
            for row in files
        ],
    }
    path = _write_json(str(job["id"]), "plan_extract", "plan_extract.json", payload)
    report(85, "Planos indexados y listos para recorte.")
    return StageExecutionResult(
        message=f"Extraccion de planos completada con {len(details)} detalle(s).",
        artifacts=[
            GeneratedArtifact(
                artifact_type="plan_extract_json",
                path=path,
                mime_type="application/json",
                meta_json={"files_count": len(files), "details_count": len(details)},
            )
        ],
    )


def _plan_review(job: dict, report: ProgressCallback) -> StageExecutionResult:
    return _review_stage(
        job,
        report,
        stage_name="plan_review",
        file_kind="plan",
        source_prefix="PLANO",
        progress_loading_message="Cargando contexto de planos extraidos.",
        progress_running_message="Revisando plano",
        complete_message="Revision tecnica de planos",
    )


def _compare_review(job: dict, report: ProgressCallback) -> StageExecutionResult:
    report(15, "Reuniendo resultados independientes de memoria y planos.")
    stage_policy = _policy("compare_review")
    requested_model_name = str(stage_policy.get("model_name") or "").strip() or None
    requested_provider = str(stage_policy.get("provider") or "").strip() or None
    memory_extract = _load_latest_artifact_json(str(job["id"]), "memory_extract_json")
    plan_extract = _load_latest_artifact_json(str(job["id"]), "plan_extract_json")
    memory_review = _load_latest_artifact_json(str(job["id"]), "memory_review_json")
    plan_review = _load_latest_artifact_json(str(job["id"]), "plan_review_json")
    selected_memory_review = _load_optional_artifact_json(str(job["id"]), "selected_memory_review_json")
    selected_plan_review = _load_optional_artifact_json(str(job["id"]), "selected_plan_review_json")
    memory_obs = list(memory_review.get("observations", []))
    plan_obs = list(plan_review.get("observations", []))
    reading_evidences = [
        *_collect_reading_evidence(selected_memory_review, "memory_selected"),
        *_collect_reading_evidence(selected_plan_review, "plan_selected"),
        *_collect_reading_evidence(memory_review, "memory"),
        *_collect_reading_evidence(plan_review, "plan"),
    ]
    memory_files = [Path(row["stored_path"]) for row in _latest_files(job["block_id"], "memory")]
    plan_files = [Path(row["stored_path"]) for row in _latest_files(job["block_id"], "plan")]

    selected_seed_observations = _build_fallback_compare_observations(selected_memory_review, selected_plan_review)
    current_seed_observations = _build_fallback_compare_observations(memory_review, plan_review)
    seed_observations = merge_compare_observations(selected_seed_observations, current_seed_observations)
    supplemental_review_payloads = []
    for label, payload in (
        ("Memoria seleccionada", selected_memory_review),
        ("Planos seleccionados", selected_plan_review),
        ("Memoria corrida actual", memory_review),
        ("Planos corrida actual", plan_review),
    ):
        if payload and (payload.get("summary") or payload.get("observations") or payload.get("reviews")):
            supplemental_review_payloads.append({"label": label, "payload": payload})

    compare_kwargs = {
        "modelo": requested_model_name,
        "proveedor": requested_provider,
        "modo_rapido": False,
        "memory_extract_payload": memory_extract,
        "plan_extract_payload": plan_extract,
        "artifact_dir": _stage_dir(str(job["id"]), "compare_review"),
        "supplemental_review_payloads": supplemental_review_payloads,
        "seed_observations": seed_observations,
        "llm_trace_callback": _build_llm_trace_recorder(str(job["id"]), "compare_review"),
    }
    supported_compare_params = set(inspect.signature(run_compare_review).parameters)
    compare_kwargs = {key: value for key, value in compare_kwargs.items() if key in supported_compare_params}
    compare_runtime = run_compare_review(
        str(job.get("project_name") or f"job-{job['id']}"),
        memory_files,
        plan_files,
        **compare_kwargs,
    )
    runtime_error = str(compare_runtime.get("error") or "").strip()
    runtime_provider = str(compare_runtime.get("provider") or requested_provider or "").strip()
    runtime_model_name = str(compare_runtime.get("resolved_model_name") or compare_runtime.get("model") or "").strip()
    runtime_review_model_name = str(
        compare_runtime.get("resolved_review_model_name") or compare_runtime.get("review_model") or runtime_model_name
    ).strip()
    effective_model_name = runtime_review_model_name or runtime_model_name
    observations = list(compare_runtime.get("observations", [])) if not runtime_error else []
    if not observations:
        observations = seed_observations
    elif selected_seed_observations:
        observations = merge_compare_observations(observations, selected_seed_observations)
    report(60, "Construyendo matriz comparativa de compatibilizacion.")
    pair_artifacts = list(compare_runtime.get("pair_artifacts", []))
    visual_evidences = list(compare_runtime.get("visual_evidences", []))
    payload = {
        "job_id": str(job["id"]),
        "stage_name": "compare_review",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "model_policy": stage_policy,
        "runtime_provider": runtime_provider,
        "runtime_model_name": runtime_model_name,
        "runtime_review_model_name": runtime_review_model_name,
        "effective_model_name": effective_model_name,
        "selected_memory_summary": selected_memory_review.get("summary", ""),
        "selected_plan_summary": selected_plan_review.get("summary", ""),
        "memory_summary": memory_review.get("summary", ""),
        "plan_summary": plan_review.get("summary", ""),
        "selected_memory_observations_count": len(selected_memory_review.get("observations", [])),
        "selected_plan_observations_count": len(selected_plan_review.get("observations", [])),
        "memory_observations_count": len(memory_obs),
        "plan_observations_count": len(plan_obs),
        "pairings_count": int(compare_runtime.get("pairings_count", 0) or 0),
        "pairings": list(compare_runtime.get("pairings", [])),
        "pair_artifacts": pair_artifacts,
        "visual_evidences": visual_evidences,
        "documents": list(compare_runtime.get("documents", [])),
        "trace": list(compare_runtime.get("trace", [])),
        "supplemental_context_used": bool(compare_runtime.get("supplemental_context_used")),
        "supplemental_contexts_count": int(compare_runtime.get("supplemental_contexts_count", 0) or 0),
        "reading_evidences_count": len(reading_evidences),
        "reading_evidences": reading_evidences,
        "runtime_error": runtime_error,
        "observations": observations,
        "summary": (
            f"Compatibilizacion estructurada con {len(memory_obs)} hallazgo(s) de memoria actual, "
            f"{len(plan_obs)} de plano actual, {len(selected_memory_review.get('observations', []))} hallazgo(s) de memoria seleccionada, "
            f"{len(selected_plan_review.get('observations', []))} de plano seleccionado y {len(observations)} observacion(es) comparativas consolidadas."
        ),
    }
    path = _write_json(str(job["id"]), "compare_review", "compare_review.json", payload)
    artifacts = [
        GeneratedArtifact(
            artifact_type="compare_review_json",
            path=path,
            mime_type="application/json",
            meta_json={"observations_count": len(observations)},
        )
    ]
    for item in pair_artifacts:
        artifact_path = Path(str(item.get("path") or ""))
        if not artifact_path.exists():
            continue
        artifact_type = str(item.get("artifact_type") or "").strip()
        if not artifact_type:
            continue
        mime_type = str(item.get("mime_type") or "application/octet-stream").strip()
        artifacts.append(
            GeneratedArtifact(
                artifact_type=artifact_type,
                path=artifact_path,
                mime_type=mime_type,
                meta_json=dict(item.get("meta_json") or {}),
            )
        )
    report(92, "Comparacion tecnica almacenada.")
    return StageExecutionResult(
        message=f"Compatibilizacion completada con {len(observations)} observacion(es).",
        artifacts=artifacts,
    )


def _quality_gate(job: dict, report: ProgressCallback) -> StageExecutionResult:
    report(20, "Verificando artefactos criticos del pipeline.")
    artifacts = list_job_artifacts(str(job["id"]))
    present = {row["artifact_type"] for row in artifacts}
    required = {
        "memory_extract_json",
        "memory_review_json",
        "plan_extract_json",
        "plan_review_json",
        "compare_review_json",
    }
    missing = sorted(required - present)
    report(70, "Construyendo control de calidad del lote tecnico.")
    payload = {
        "job_id": str(job["id"]),
        "stage_name": "quality_gate",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "model_policy": _policy("quality_gate"),
        "required_artifacts": sorted(required),
        "missing_artifacts": missing,
        "quality_status": "ok" if not missing else "warning",
    }
    path = _write_json(str(job["id"]), "quality_gate", "quality_gate.json", payload)
    report(95, "Quality gate actualizado.")
    return StageExecutionResult(
        message="Quality gate completado." if not missing else "Quality gate completado con advertencias.",
        artifacts=[
            GeneratedArtifact(
                artifact_type="quality_gate_json",
                path=path,
                mime_type="application/json",
                meta_json={"missing_count": len(missing), "quality_status": payload["quality_status"]},
            )
        ],
    )


def _final_report(job: dict, report: ProgressCallback) -> StageExecutionResult:
    report(15, "Consolidando reporte final del pipeline.")
    compare_review = _load_latest_artifact_json(str(job["id"]), "compare_review_json")
    quality_gate = _load_latest_artifact_json(str(job["id"]), "quality_gate_json")
    project = get_project(int(job["project_id"])) if job.get("project_id") is not None else None
    block = get_block(int(job["block_id"])) if job.get("block_id") is not None else None
    memory_files = _latest_files(job["block_id"], "memory")
    plan_files = _latest_files(job["block_id"], "plan")
    reading_evidences = list(compare_review.get("reading_evidences", []))
    visual_evidences = list(compare_review.get("visual_evidences", []))
    effective_model_name = str(
        compare_review.get("effective_model_name")
        or compare_review.get("runtime_review_model_name")
        or compare_review.get("runtime_model_name")
        or _policy("final_report").get("model_name")
        or ""
    ).strip()
    effective_provider = str(compare_review.get("runtime_provider") or "").strip()
    report(65, "Redactando reporte final resumido.")
    report_payload = {
        "job_id": str(job["id"]),
        "stage_name": "final_report",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "model_policy": _policy("final_report"),
        "effective_model_name": effective_model_name,
        "effective_provider": effective_provider,
        "compare_summary": compare_review.get("summary", ""),
        "quality_status": quality_gate.get("quality_status", "unknown"),
        "observations_count": len(compare_review.get("observations", [])),
        "reading_evidences_count": len(reading_evidences),
        "reading_evidences": reading_evidences[:8],
        "visual_evidences_count": len(visual_evidences),
        "visual_evidences": visual_evidences[:8],
        "top_observations": [
            item.get("titulo_ia", "")
            for item in compare_review.get("observations", [])[:5]
            if item.get("titulo_ia")
        ],
        "project_name": (project or {}).get("name") or f"Proyecto {job['project_id']}",
        "block_name": (block or {}).get("name") or f"Bloque {job['block_id']}",
    }
    json_path = _write_json(str(job["id"]), "final_report", "final_report.json", report_payload)
    docx_bytes = generate_report_docx_bytes(
        project_name=report_payload["project_name"],
        plan_name=", ".join(item["original_name"] for item in plan_files) or "Sin plano",
        memory_name=", ".join(item["original_name"] for item in memory_files) or "Sin memoria",
        analysis_started_at=str(job.get("created_at") or ""),
        model_name=effective_model_name,
        observations=list(compare_review.get("observations", [])),
        evidences=visual_evidences,
        reading_evidences=reading_evidences,
    )
    md_lines = [
        f"# LUNA - Reporte final del job {job['id']}",
        "",
        f"- Estado de calidad: {quality_gate.get('quality_status', 'unknown')}",
        f"- Observaciones detectadas: {len(compare_review.get('observations', []))}",
        f"- Recortes de lectura citados: {len(reading_evidences)}",
        f"- Modelo aplicado en compatibilizacion: {effective_model_name or '-'}",
        "",
        "## Resumen comparativo",
        str(compare_review.get("summary", "")),
        "",
        "## Observaciones principales",
        *[
            f"- {item}"
            for item in report_payload["top_observations"]
        ],
    ]
    reading_md_lines = _reading_evidence_markdown_lines(reading_evidences)
    if reading_md_lines:
        md_lines.extend(["", "## Evidencia de lectura verificada", *reading_md_lines])
    md_content = "\n".join(md_lines)
    md_path = _write_markdown(str(job["id"]), "final_report", "final_report.md", md_content)
    artifacts = [
        GeneratedArtifact(
            artifact_type="final_report_json",
            path=json_path,
            mime_type="application/json",
            meta_json={"observations_count": report_payload["observations_count"]},
        ),
        GeneratedArtifact(
            artifact_type="final_report_md",
            path=md_path,
            mime_type="text/markdown",
            meta_json={"observations_count": report_payload["observations_count"]},
        ),
    ]
    if docx_bytes:
        docx_path = _write_bytes(str(job["id"]), "final_report", f"Informe_{job['id']}.docx", docx_bytes)
        artifacts.append(
            GeneratedArtifact(
                artifact_type="final_report_docx",
                path=docx_path,
                mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                meta_json={"observations_count": report_payload["observations_count"]},
            )
        )
    report(96, "Reporte final generado.")
    return StageExecutionResult(
        message="Reporte final del pipeline generado.",
        artifacts=artifacts,
    )


STAGE_HANDLERS = {
    "memory_extract": _memory_extract,
    "memory_review": _memory_review,
    "plan_extract": _plan_extract,
    "plan_review": _plan_review,
    "compare_review": _compare_review,
    "quality_gate": _quality_gate,
    "final_report": _final_report,
}


def execute_stage(job: dict, stage_name: str, report: ProgressCallback) -> StageExecutionResult:
    handler = STAGE_HANDLERS.get(stage_name)
    if not handler:
        raise ValueError(f"No existe handler para la etapa {stage_name}.")
    return handler(job, report)
