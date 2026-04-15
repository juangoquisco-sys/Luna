from __future__ import annotations

import os
import json
from pathlib import Path
from time import perf_counter
from typing import Any

from luna.compare_context import build_compare_prompt_appendix, merge_compare_observations
from luna.model_selection import display_model_name, resolve_requested_model
from luna.plan_vector_runtime import render_detail_crop
from luna.vlm_pair_runtime import (
    build_vlm_pair_prompt,
    call_openai_compatible_vision,
    flatten_memory_anchors,
    flatten_plan_details,
    pair_memory_to_plan_details,
)


def _compare_hooks() -> dict[str, Any]:
    from luna import web_app as wa

    return {
        "extract_document_text": wa.extract_document_text,
        "pick_llm_backend": wa._pick_llm_backend,
        "choose_runtime_model": wa._choose_runtime_model,
        "get_runtime_compatible_models": wa._get_runtime_compatible_models,
        "select_best_available_model": wa._select_best_available_model,
        "select_premium_validation_model": wa._select_premium_validation_model,
        "split_text_sections": wa._split_text_sections,
        "select_relevant_memory_sections": wa._select_relevant_memory_sections,
        "build_element_pairings": wa._build_element_pairings,
        "build_element_pair_prompt": wa._build_element_pair_prompt,
        "select_plan_context": wa._select_plan_context,
        "build_chunk_prompt": wa._build_chunk_prompt,
        "call_llm": wa._call_llm,
        "parse_observations": wa._parse_observations,
        "prepare_final_observations": wa._prepare_final_observations,
        "apply_pairing_context": wa._apply_pairing_context,
        "needs_review_pass": wa._needs_review_pass,
        "build_review_prompt": wa._build_review_prompt,
        "summarize_document_understanding": wa._summarize_document_understanding,
        "max_chars_per_doc": wa.MAX_CHARS_PER_DOC,
    }


def _call_pair_model(
    *,
    hooks: dict[str, Any],
    prompt: str,
    image_path: Path,
    model: str,
    provider: str,
    base_url: str,
    fallback_context: str,
) -> str:
    if provider == "openai_compatible":
        return call_openai_compatible_vision(
            prompt=prompt,
            image_path=image_path,
            model=model,
            base_url=base_url,
            api_key=os.getenv("LUNA_LLM_API_KEY", "").strip(),
        )
    text_prompt = (
        f"{prompt}\n\n"
        f"CONTEXTO ADICIONAL DE RESCATE SI NO PUEDES VER LA IMAGEN:\n{fallback_context[:2200]}"
    )
    return hooks["call_llm"](
        text_prompt,
        model,
        provider,
        base_url=base_url,
        num_predict=1100,
        num_ctx=4096,
    )


def _structured_compare_review(
    project_name: str,
    *,
    hooks: dict[str, Any],
    provider: str,
    provider_label: str,
    active_url: str,
    model: str,
    resolved_model_name: str,
    memory_extract_payload: dict[str, Any],
    plan_extract_payload: dict[str, Any],
    supplemental_review_payloads: list[dict[str, Any]] | None,
    seed_observations: list[dict[str, Any]] | None,
    llm_trace_callback: Any | None,
    artifact_dir: Path | None,
) -> dict[str, Any]:
    prompt_appendix = build_compare_prompt_appendix(supplemental_review_payloads or [])

    def _with_supplemental_context(prompt_text: str) -> str:
        if not prompt_appendix:
            return prompt_text
        return (
            f"{prompt_text}\n\n{prompt_appendix}\n\n"
            "INSTRUCCION ADICIONAL: Contrasta este contexto complementario con la corrida actual. "
            "Si hay coincidencia fuerte, refuerza el hallazgo; si hay conflicto, explica la discrepancia sin inventar datos."
        )

    pairings = pair_memory_to_plan_details(
        memory_extract_payload,
        plan_extract_payload,
        max_pairs=12,
    )
    if not pairings:
        return {}

    observations: list[dict[str, Any]] = []
    trace: list[str] = []
    pair_artifacts: list[dict[str, Any]] = []
    visual_evidences: list[dict[str, str]] = []

    output_dir = artifact_dir or (Path.cwd() / "_compare_runtime_artifacts")
    output_dir.mkdir(parents=True, exist_ok=True)

    for idx, pairing in enumerate(pairings, start=1):
        detail = pairing.get("detail") or {}
        source_pdf_path = Path(str(detail.get("source_pdf_path") or "")).resolve()
        crop_path = output_dir / f"{detail.get('detail_id', f'detail_{idx}')}.png"
        crop_ok = render_detail_crop(source_pdf_path, detail, crop_path)
        if crop_ok:
            pairing["crop_path"] = str(crop_path)
            visual_evidences.append(
                {
                    "label": str(detail.get("detail_title") or crop_path.name),
                    "path": str(crop_path),
                    "kind": "plan_detail_crop",
                    "source": str(source_pdf_path.name),
                }
            )
            pair_artifacts.append(
                {
                    "artifact_type": "plan_detail_crop_png",
                    "path": str(crop_path),
                    "mime_type": "image/png",
                    "meta_json": {
                        "pair_id": pairing.get("pair_id", ""),
                        "element": pairing.get("element", ""),
                        "detail_title": pairing.get("detail_title", ""),
                    },
                }
            )

        prompt = _with_supplemental_context(build_vlm_pair_prompt(project_name, pairing))
        started_at = perf_counter()
        try:
            raw_response = _call_pair_model(
                hooks=hooks,
                prompt=prompt,
                image_path=crop_path,
                model=model,
                provider=provider,
                base_url=active_url,
                fallback_context=pairing.get("memory_anchor_text", ""),
            )
        except Exception as exc:
            if llm_trace_callback:
                llm_trace_callback(
                    {
                        "stage_name": "compare_review",
                        "provider": provider_label,
                        "model_name": resolved_model_name,
                        "prompt_version": "compare_vlm_pair",
                        "input_tokens": max(1, len(prompt) // 4),
                        "output_tokens": 0,
                        "latency_ms": int((perf_counter() - started_at) * 1000),
                        "status": "failed",
                        "prompt_text": prompt,
                        "response_text": "",
                        "error": str(exc),
                        "pairing_element": pairing.get("element", ""),
                    }
                )
            raise

        if llm_trace_callback:
            llm_trace_callback(
                {
                    "stage_name": "compare_review",
                    "provider": provider_label,
                    "model_name": resolved_model_name,
                    "prompt_version": "compare_vlm_pair",
                    "input_tokens": max(1, len(prompt) // 4),
                    "output_tokens": max(1, len(raw_response) // 4),
                    "latency_ms": int((perf_counter() - started_at) * 1000),
                    "status": "completed",
                    "prompt_text": prompt,
                    "response_text": raw_response,
                    "pairing_element": pairing.get("element", ""),
                }
            )

        parsed = hooks["prepare_final_observations"](hooks["parse_observations"](raw_response))
        enriched: list[dict[str, Any]] = []
        for obs in parsed:
            updated = dict(obs)
            updated["pair_id"] = pairing.get("pair_id", "")
            updated["detail_title"] = pairing.get("detail_title", "")
            updated["crop_path"] = pairing.get("crop_path", "")
            updated["memory_anchor_text"] = pairing.get("memory_anchor_text", "")
            updated["vlm_model"] = resolved_model_name
            updated["elemento"] = str(updated.get("elemento") or pairing.get("element") or "").strip()
            updated["ubicacion"] = str(
                updated.get("ubicacion")
                or f"{pairing.get('detail_title', '')} | pagina {detail.get('page_number', '')}"
            ).strip()
            updated["memoria_calculo"] = str(
                updated.get("memoria_calculo") or pairing.get("memory_anchor_text") or ""
            ).strip()
            updated["plano_cad"] = str(
                updated.get("plano_cad") or pairing.get("detail_title") or ""
            ).strip()
            enriched.append(updated)
        observations.extend(enriched)
        trace.append(
            f"Par {idx}/{len(pairings)}: {pairing.get('element', '')} -> {len(enriched)} obs"
        )

        pair_json_path = output_dir / f"{detail.get('detail_id', f'pair_{idx}')}.json"
        pair_json_path.write_text(
            hooks.get("serialize_pairing_json", lambda payload: json.dumps(payload, ensure_ascii=False, indent=2))(
                {
                    "pair_id": pairing.get("pair_id", ""),
                    "element": pairing.get("element", ""),
                    "memory_anchor_id": (pairing.get("memory_anchor") or {}).get("anchor_id", ""),
                    "detail_id": detail.get("detail_id", ""),
                    "memory_anchor_text": pairing.get("memory_anchor_text", ""),
                    "detail_title": pairing.get("detail_title", ""),
                    "crop_path": pairing.get("crop_path", ""),
                    "pairing_score": pairing.get("pairing_score", 0),
                }
            ),
            encoding="utf-8",
        )
        pair_artifacts.append(
            {
                "artifact_type": "compare_pairing_json",
                "path": str(pair_json_path),
                "mime_type": "application/json",
                "meta_json": {
                    "pair_id": pairing.get("pair_id", ""),
                    "element": pairing.get("element", ""),
                },
            }
        )

    observations = merge_compare_observations(seed_observations or [], observations)
    observations = hooks["prepare_final_observations"](observations)
    return {
        "provider": provider_label,
        "model": model,
        "resolved_model_name": resolved_model_name,
        "review_model": model,
        "resolved_review_model_name": resolved_model_name,
        "memory_sections_count": len(flatten_memory_anchors(memory_extract_payload)),
        "plan_sections_count": len(flatten_plan_details(plan_extract_payload)),
        "pairings_count": len(pairings),
        "pairings": pairings,
        "pair_artifacts": pair_artifacts,
        "visual_evidences": visual_evidences,
        "observations": observations,
        "trace": trace,
        "supplemental_context_used": bool(prompt_appendix),
        "supplemental_contexts_count": len(supplemental_review_payloads or []),
        "documents": [
            {
                "label": f"MEMORIA: {item.get('name', '')}",
                "summary": item.get("summary", ""),
                "chars": sum(len(str(anchor.get('excerpt_text') or '')) for anchor in item.get("anchors", [])),
            }
            for item in list(memory_extract_payload.get("reviews", []))
        ]
        + [
            {
                "label": f"PLANO: {item.get('name', '')}",
                "summary": item.get("summary", ""),
                "chars": sum(len(str(detail.get('detail_title') or '')) for detail in item.get("details", [])),
            }
            for item in list(plan_extract_payload.get("reviews", []))
        ],
    }


def run_compare_review(
    project_name: str,
    memory_paths: list[Path],
    plan_paths: list[Path],
    *,
    modelo: str | None = None,
    proveedor: str | None = None,
    modo_rapido: bool = False,
    memory_extract_payload: dict[str, Any] | None = None,
    plan_extract_payload: dict[str, Any] | None = None,
    artifact_dir: Path | None = None,
    supplemental_review_payloads: list[dict[str, Any]] | None = None,
    seed_observations: list[dict[str, Any]] | None = None,
    llm_trace_callback: Any | None = None,
) -> dict[str, Any]:
    hooks = _compare_hooks()
    provider, active_url, available_models = hooks["pick_llm_backend"]()
    if not available_models:
        return {"error": "No se encontro un backend LLM disponible para la compatibilizacion."}

    provider_label = str(proveedor or provider or "").strip().lower()
    choose_runtime_model = hooks.get("choose_runtime_model")
    if callable(choose_runtime_model):
        model, _ = choose_runtime_model(
            available_models,
            provider=provider,
            base_url=active_url,
            requested_model=modelo,
            requested_provider=proveedor,
            modo_rapido=modo_rapido,
        )
    else:
        model = resolve_requested_model(available_models, model_name=modelo, provider_name=proveedor)
        if not model:
            model = hooks["select_best_available_model"](available_models, modo_rapido=modo_rapido)
    resolved_model_name = display_model_name(model)

    if memory_extract_payload and plan_extract_payload:
        structured = _structured_compare_review(
            project_name,
            hooks=hooks,
            provider=provider,
            provider_label=provider_label,
            active_url=active_url,
            model=model,
            resolved_model_name=resolved_model_name,
            memory_extract_payload=memory_extract_payload,
            plan_extract_payload=plan_extract_payload,
            supplemental_review_payloads=supplemental_review_payloads,
            seed_observations=seed_observations,
            llm_trace_callback=llm_trace_callback,
            artifact_dir=artifact_dir,
        )
        if structured:
            return structured

    prompt_appendix = build_compare_prompt_appendix(supplemental_review_payloads or [])

    def _with_supplemental_context(prompt_text: str) -> str:
        if not prompt_appendix:
            return prompt_text
        return (
            f"{prompt_text}\n\n{prompt_appendix}\n\n"
            "INSTRUCCION ADICIONAL: Contrasta este contexto complementario con la corrida actual. "
            "Si hay coincidencia fuerte, refuerza el hallazgo; si hay conflicto, explica la discrepancia sin inventar datos."
        )

    docs: list[tuple[str, str]] = []
    for path in memory_paths:
        if path.exists():
            docs.append((f"MEMORIA: {path.name}", hooks["extract_document_text"](path)))
    for path in plan_paths:
        if path.exists():
            docs.append((f"PLANO: {path.name}", hooks["extract_document_text"](path)))

    if not docs:
        return {"error": "No se encontraron documentos validos para compatibilizar."}

    max_chars = 3500 if modo_rapido else hooks["max_chars_per_doc"]
    num_predict = 2200 if modo_rapido else 2800
    num_ctx = 2048 if modo_rapido else 4096

    memory_docs = [(label, content) for label, content in docs if label.startswith("MEMORIA:")]
    plan_docs = [(label, content) for label, content in docs if label.startswith("PLANO:")]
    memory_sections: list[dict[str, str]] = []
    plan_sections: list[dict[str, str]] = []

    for label, content in memory_docs:
        memory_sections.extend(
            hooks["split_text_sections"](content, label, target_chars=1800 if modo_rapido else 2400)
        )
    for label, content in plan_docs:
        plan_sections.extend(
            hooks["split_text_sections"](content, label, target_chars=1600 if modo_rapido else 2200)
        )

    if not memory_sections:
        memory_sections = [{"title": "MEMORIA", "content": "\n\n".join(content for _, content in memory_docs)[:3000]}]
    if not plan_sections:
        plan_sections = [{"title": "PLANO", "content": "\n\n".join(content for _, content in plan_docs)[:3000]}]

    max_sections = 4 if modo_rapido else min(8, len(memory_sections))
    selected_memory_sections = hooks["select_relevant_memory_sections"](memory_sections, max_sections)
    element_pairings = hooks["build_element_pairings"](
        selected_memory_sections,
        plan_sections,
        max_pairs=6 if modo_rapido else 12,
    )

    observations: list[dict[str, Any]] = []
    trace: list[str] = []
    total_sections = max(len(element_pairings) or len(selected_memory_sections), 1)

    if element_pairings:
        for idx, pairing in enumerate(element_pairings, start=1):
            chunk_prompt = _with_supplemental_context(hooks["build_element_pair_prompt"](project_name, pairing))
            started_at = perf_counter()
            try:
                raw_chunk = hooks["call_llm"](
                    chunk_prompt,
                    model,
                    provider,
                    base_url=active_url,
                    num_predict=max(900, num_predict // 3),
                    num_ctx=num_ctx,
                )
            except Exception as exc:
                if llm_trace_callback:
                    llm_trace_callback(
                        {
                            "stage_name": "compare_review",
                            "provider": provider_label,
                            "model_name": resolved_model_name,
                            "prompt_version": "compare_element_pair",
                            "input_tokens": max(1, len(chunk_prompt) // 4),
                            "output_tokens": 0,
                            "latency_ms": int((perf_counter() - started_at) * 1000),
                            "status": "failed",
                            "prompt_text": chunk_prompt,
                            "response_text": "",
                            "error": str(exc),
                            "pairing_element": pairing.get("element", ""),
                        }
                    )
                raise
            if llm_trace_callback:
                llm_trace_callback(
                    {
                        "stage_name": "compare_review",
                        "provider": provider_label,
                        "model_name": resolved_model_name,
                        "prompt_version": "compare_element_pair",
                        "input_tokens": max(1, len(chunk_prompt) // 4),
                        "output_tokens": max(1, len(raw_chunk) // 4),
                        "latency_ms": int((perf_counter() - started_at) * 1000),
                        "status": "completed",
                        "prompt_text": chunk_prompt,
                        "response_text": raw_chunk,
                        "pairing_element": pairing.get("element", ""),
                    }
                )
            chunk_obs = hooks["prepare_final_observations"](
                hooks["apply_pairing_context"](hooks["parse_observations"](raw_chunk), pairing)
            )
            trace.append(f"Elemento {idx}/{total_sections}: {pairing.get('element', '')} -> {len(chunk_obs)} obs")
            observations.extend(chunk_obs)
    else:
        for idx, mem_section in enumerate(selected_memory_sections, start=1):
            plan_context = hooks["select_plan_context"](mem_section, plan_sections, max_sections=2 if modo_rapido else 3)
            chunk_prompt = _with_supplemental_context(hooks["build_chunk_prompt"](project_name, mem_section, plan_context))
            started_at = perf_counter()
            try:
                raw_chunk = hooks["call_llm"](
                    chunk_prompt,
                    model,
                    provider,
                    base_url=active_url,
                    num_predict=max(1200, num_predict // 2),
                    num_ctx=num_ctx,
                )
            except Exception as exc:
                if llm_trace_callback:
                    llm_trace_callback(
                        {
                            "stage_name": "compare_review",
                            "provider": provider_label,
                            "model_name": resolved_model_name,
                            "prompt_version": "compare_section_chunk",
                            "input_tokens": max(1, len(chunk_prompt) // 4),
                            "output_tokens": 0,
                            "latency_ms": int((perf_counter() - started_at) * 1000),
                            "status": "failed",
                            "prompt_text": chunk_prompt,
                            "response_text": "",
                            "error": str(exc),
                            "section_title": mem_section.get("title", ""),
                        }
                    )
                raise
            if llm_trace_callback:
                llm_trace_callback(
                    {
                        "stage_name": "compare_review",
                        "provider": provider_label,
                        "model_name": resolved_model_name,
                        "prompt_version": "compare_section_chunk",
                        "input_tokens": max(1, len(chunk_prompt) // 4),
                        "output_tokens": max(1, len(raw_chunk) // 4),
                        "latency_ms": int((perf_counter() - started_at) * 1000),
                        "status": "completed",
                        "prompt_text": chunk_prompt,
                        "response_text": raw_chunk,
                        "section_title": mem_section.get("title", ""),
                    }
                )
            chunk_obs = hooks["prepare_final_observations"](hooks["parse_observations"](raw_chunk))
            trace.append(f"Seccion {idx}/{total_sections}: {mem_section.get('title', 'MEMORIA')} -> {len(chunk_obs)} obs")
            observations.extend(chunk_obs)

    observations = merge_compare_observations(seed_observations or [], observations)
    observations = hooks["prepare_final_observations"](observations)
    review_model = model
    resolved_review_model_name = resolved_model_name
    if hooks["needs_review_pass"](observations):
        if not modo_rapido:
            compatible_models = hooks.get("get_runtime_compatible_models")
            if callable(compatible_models):
                review_candidates = compatible_models(available_models, provider=provider, base_url=active_url)
            else:
                review_candidates = available_models
            review_model = hooks["select_premium_validation_model"](review_candidates, fallback_model=model)
        resolved_review_model_name = display_model_name(review_model)
        review_prompt = _with_supplemental_context(
            hooks["build_review_prompt"](project_name, docs, observations, max_chars=max_chars)
        )
        started_at = perf_counter()
        try:
            refined_response = hooks["call_llm"](
                review_prompt,
                review_model,
                provider,
                base_url=active_url,
                num_predict=max(num_predict, 2600),
                num_ctx=max(num_ctx, 4096),
            )
        except Exception as exc:
            if llm_trace_callback:
                llm_trace_callback(
                    {
                        "stage_name": "compare_review",
                        "provider": provider_label,
                        "model_name": resolved_review_model_name,
                        "prompt_version": "compare_review_pass",
                        "input_tokens": max(1, len(review_prompt) // 4),
                        "output_tokens": 0,
                        "latency_ms": int((perf_counter() - started_at) * 1000),
                        "status": "failed",
                        "prompt_text": review_prompt,
                        "response_text": "",
                        "error": str(exc),
                    }
                )
            raise
        if llm_trace_callback:
            llm_trace_callback(
                {
                    "stage_name": "compare_review",
                    "provider": provider_label,
                    "model_name": resolved_review_model_name,
                    "prompt_version": "compare_review_pass",
                    "input_tokens": max(1, len(review_prompt) // 4),
                    "output_tokens": max(1, len(refined_response) // 4),
                    "latency_ms": int((perf_counter() - started_at) * 1000),
                    "status": "completed",
                    "prompt_text": review_prompt,
                    "response_text": refined_response,
                }
            )
        refined_observations = hooks["prepare_final_observations"](hooks["parse_observations"](refined_response))
        if len(refined_observations) >= len(observations):
            observations = refined_observations
            trace.append(f"Segunda pasada aplicada con {review_model}")

    return {
        "provider": provider_label,
        "model": model,
        "resolved_model_name": resolved_model_name,
        "review_model": review_model,
        "resolved_review_model_name": resolved_review_model_name,
        "memory_sections_count": len(memory_sections),
        "plan_sections_count": len(plan_sections),
        "pairings_count": len(element_pairings),
        "observations": observations,
        "trace": trace,
        "supplemental_context_used": bool(prompt_appendix),
        "supplemental_contexts_count": len(supplemental_review_payloads or []),
        "documents": [
            {
                "label": label,
                "summary": hooks["summarize_document_understanding"](content, label),
                "chars": len(content or ""),
            }
            for label, content in docs
        ],
    }
