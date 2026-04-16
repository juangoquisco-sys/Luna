from __future__ import annotations

from datetime import datetime
from pathlib import Path
from time import perf_counter
from typing import Any

from luna.model_selection import display_model_name, resolve_requested_model


def _review_hooks() -> dict[str, Any]:
    from luna import web_app as wa

    return {
        "extract_document_text": wa.extract_document_text,
        "build_reading_evidence": wa.build_reading_evidence,
        "sanitize_review_source_text": wa._sanitize_review_source_text,
        "pick_llm_backend": wa._pick_llm_backend,
        "choose_runtime_model": wa._choose_runtime_model,
        "select_best_available_model": wa._select_best_available_model,
        "split_text_sections": wa._split_text_sections,
        "build_document_windows": wa._build_document_windows,
        "select_relevant_memory_sections": wa._select_relevant_memory_sections,
        "estimate_single_document_target_count": wa._estimate_single_document_target_count,
        "prepare_final_observations": wa._prepare_final_observations,
        "enrich_single_document_observations": wa._enrich_single_document_observations,
        "build_memory_internal_consistency_observations": wa._build_memory_internal_consistency_observations,
        "build_single_document_second_pass_prompt": wa._build_single_document_second_pass_prompt,
        "call_llm": wa._call_llm,
        "parse_observations": wa._parse_observations,
        "inject_single_document_context": wa._inject_single_document_context,
        "build_single_document_fallback_observations": wa._build_single_document_fallback_observations,
        "generate_marked_review_docx_bytes": wa.generate_marked_review_docx_bytes,
        "summarize_document_understanding": wa._summarize_document_understanding,
        "section_technical_score": wa._section_technical_score,
    }


def run_document_review(
    path: Path,
    source_label: str,
    nombre: str | None = None,
    modelo: str | None = None,
    proveedor: str | None = None,
    modo_rapido: bool = True,
    llm_trace_callback: Any | None = None,
) -> dict[str, Any]:
    hooks = _review_hooks()

    if not path.exists():
        return {"error": "Archivo no disponible", "path": str(path)}

    extracted_text = hooks["sanitize_review_source_text"](hooks["extract_document_text"](path))
    if not (extracted_text or "").strip():
        return {"error": "No se pudo extraer texto util del archivo", "path": str(path)}
    reading_evidence = hooks["build_reading_evidence"](path, extracted_text)

    provider, active_url, available_models = hooks["pick_llm_backend"]()
    if not available_models:
        return {
            "error": "No se encontro un backend LLM disponible para ejecutar la revision.",
            "path": str(path),
        }

    provider_label = str(proveedor or provider or "").strip().lower()
    choose_runtime_model = hooks.get("choose_runtime_model")
    if callable(choose_runtime_model):
        selected_model, _ = choose_runtime_model(
            available_models,
            provider=provider,
            base_url=active_url,
            requested_model=modelo,
            requested_provider=proveedor,
            modo_rapido=modo_rapido,
        )
    else:
        selected_model = resolve_requested_model(available_models, model_name=modelo, provider_name=proveedor)
        if not selected_model:
            selected_model = hooks["select_best_available_model"](available_models, modo_rapido=modo_rapido)
    resolved_model_name = display_model_name(selected_model)

    raw_sections = hooks["split_text_sections"](
        extracted_text,
        source_label,
        target_chars=1800 if modo_rapido else 2400,
    )
    if source_label.upper().startswith("MEMORIA"):
        if "=== PAGINA " in extracted_text.upper():
            sections = raw_sections
        else:
            sections = hooks["build_document_windows"](
                extracted_text,
                source_label,
                target_chars=2400 if modo_rapido else 3000,
            )
        selected_sections = hooks["select_relevant_memory_sections"](sections, 3 if modo_rapido else 4)
    else:
        sections = raw_sections
        sorted_sections = sorted(sections, key=hooks["section_technical_score"], reverse=True)
        selected_sections = sorted_sections[: 2 if modo_rapido else 4]
    if not selected_sections:
        fallback_pool = sections if sections else raw_sections
        selected_sections = fallback_pool[:3] if fallback_pool else []

    observations: list[dict[str, Any]] = []
    is_memory = source_label.upper().startswith("MEMORIA")
    target_count = hooks["estimate_single_document_target_count"](source_label, selected_sections)
    llm_error = ""
    if is_memory:
        consistency_source = sections if sections else raw_sections
        observations = hooks["prepare_final_observations"](
            [
                *observations,
                *hooks["build_memory_internal_consistency_observations"](
                    consistency_source[: 18 if modo_rapido else 24]
                ),
            ]
        )

    review_sections = selected_sections[: 2 if modo_rapido else 4]
    if review_sections and (len(observations) < target_count or not observations):
        review_prompt = hooks["build_single_document_second_pass_prompt"](
            nombre or path.stem,
            source_label,
            review_sections,
            observations,
        )
        started_at = perf_counter()
        try:
            review_raw = hooks["call_llm"](
                review_prompt,
                selected_model,
                provider,
                base_url=active_url,
                num_predict=1100 if modo_rapido else 1800,
                num_ctx=4096,
            )
            if llm_trace_callback:
                llm_trace_callback(
                    {
                        "stage_name": "single_document_review",
                        "provider": provider_label,
                        "model_name": resolved_model_name,
                        "prompt_version": "single_document_second_pass",
                        "input_tokens": max(1, len(review_prompt) // 4),
                        "output_tokens": max(1, len(review_raw) // 4),
                        "latency_ms": int((perf_counter() - started_at) * 1000),
                        "status": "completed",
                        "prompt_text": review_prompt,
                        "response_text": review_raw,
                        "source_label": source_label,
                    }
                )
            review_obs = hooks["inject_single_document_context"](
                hooks["parse_observations"](review_raw),
                review_sections[0] if review_sections else None,
                source_label,
            )
            observations = hooks["prepare_final_observations"]([*observations, *review_obs])
        except Exception as exc:
            if llm_trace_callback:
                llm_trace_callback(
                    {
                        "stage_name": "single_document_review",
                        "provider": provider_label,
                        "model_name": resolved_model_name,
                        "prompt_version": "single_document_second_pass",
                        "input_tokens": max(1, len(review_prompt) // 4),
                        "output_tokens": 0,
                        "latency_ms": int((perf_counter() - started_at) * 1000),
                        "status": "failed",
                        "prompt_text": review_prompt,
                        "response_text": "",
                        "error": str(exc),
                        "source_label": source_label,
                    }
                )
            llm_error = str(exc)

    if not observations:
        observations = hooks["prepare_final_observations"](
            [
                *observations,
                *hooks["build_single_document_fallback_observations"](selected_sections, source_label),
            ]
        )

    enrich_single_document_observations = hooks.get("enrich_single_document_observations")
    if callable(enrich_single_document_observations) and observations:
        observations = enrich_single_document_observations(
            observations,
            sections if sections else raw_sections,
            source_label,
            extracted_text,
            reading_evidence,
        )
        observations = hooks["prepare_final_observations"](observations)

    preview_lines = [line.strip() for line in extracted_text.splitlines() if line.strip()]
    preview_text = "\n".join(preview_lines[:40])[:3500]
    marked_docx = None
    marked_docx_name = ""
    if path.suffix.lower() in {".docx", ".doc"}:
        marked_docx = hooks["generate_marked_review_docx_bytes"](path, observations)
        if marked_docx:
            marked_docx_name = f"{path.stem}_revisado_ia.docx"

    return {
        "path": str(path),
        "name": path.name,
        "summary": hooks["summarize_document_understanding"](extracted_text, source_label),
        "preview": preview_text or "Sin texto util visible en la revision previa.",
        "chars": len(extracted_text or ""),
        "reading_evidence": reading_evidence,
        "reading_clips": list(reading_evidence.get("snippets") or []),
        "reviewed_at": datetime.now().isoformat(timespec="seconds"),
        "observations": observations,
        "provider": provider_label,
        "model": selected_model,
        "resolved_model_name": resolved_model_name,
        "marked_docx_bytes": marked_docx,
        "marked_docx_name": marked_docx_name,
        "warning": llm_error,
    }
