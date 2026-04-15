from __future__ import annotations

from pathlib import Path
from time import perf_counter
from typing import Any

from luna.compare_context import build_compare_prompt_appendix, merge_compare_observations
from luna.model_selection import display_model_name, resolve_requested_model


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


def run_compare_review(
    project_name: str,
    memory_paths: list[Path],
    plan_paths: list[Path],
    *,
    modelo: str | None = None,
    proveedor: str | None = None,
    modo_rapido: bool = False,
    supplemental_review_payloads: list[dict[str, Any]] | None = None,
    seed_observations: list[dict[str, Any]] | None = None,
    llm_trace_callback: Any | None = None,
) -> dict[str, Any]:
    hooks = _compare_hooks()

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
