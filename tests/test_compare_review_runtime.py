from __future__ import annotations

from pathlib import Path

from luna.compare_review_runtime import run_compare_review


def test_run_compare_review_builds_observations_from_pairings(tmp_path, monkeypatch):
    memory_path = tmp_path / "memoria.docx"
    plan_path = tmp_path / "plano.pdf"
    memory_path.write_text("memoria", encoding="utf-8")
    plan_path.write_text("plano", encoding="utf-8")

    monkeypatch.setattr(
        "luna.compare_review_runtime._compare_hooks",
        lambda: {
            "extract_document_text": lambda path: f"contenido de {path.name}",
            "pick_llm_backend": lambda: ("openai", "http://backend", ["gpt-5.4-pro"]),
            "select_best_available_model": lambda models, modo_rapido=False: "gpt-5.4-pro",
            "select_premium_validation_model": lambda models, fallback_model="": "gpt-5.4-pro",
            "split_text_sections": lambda text, label, target_chars=0: [{"title": label, "content": text}],
            "select_relevant_memory_sections": lambda sections, max_sections: sections,
            "build_element_pairings": lambda memory_sections, plan_sections, max_pairs=0: [
                {"element": "C-101", "memory_section": memory_sections[0], "plan_sections": plan_sections}
            ],
            "build_element_pair_prompt": lambda project_name, pairing: "prompt",
            "select_plan_context": lambda memory_section, plan_sections, max_sections=3: "context",
            "build_chunk_prompt": lambda project_name, memory_section, plan_context: "chunk-prompt",
            "call_llm": lambda prompt, model, provider, base_url="", num_predict=0, num_ctx=0: '{"observaciones":[{"titulo_ia":"Obs C-101","elemento":"C-101","ubicacion":"Eje 1","memoria_calculo":"25x60","plano_cad":"25x50","resumen_ia":"Detalle","recomendacion_ia":"Corregir"}]}',
            "parse_observations": lambda raw: [
                {
                    "titulo_ia": "Obs C-101",
                    "elemento": "C-101",
                    "ubicacion": "Eje 1",
                    "memoria_calculo": "25x60",
                    "plano_cad": "25x50",
                    "resumen_ia": "Detalle",
                    "recomendacion_ia": "Corregir",
                }
            ],
            "prepare_final_observations": lambda items: items,
            "apply_pairing_context": lambda items, pairing: items,
            "needs_review_pass": lambda observations: False,
            "build_review_prompt": lambda project_name, docs, observations, max_chars=None: "review",
            "summarize_document_understanding": lambda content, label: f"Resumen {label}",
            "max_chars_per_doc": 5000,
        },
    )

    traces: list[dict] = []
    result = run_compare_review(
        "Proyecto Demo",
        [memory_path],
        [plan_path],
        modo_rapido=False,
        supplemental_review_payloads=[
            {
                "label": "Memoria seleccionada",
                "payload": {
                    "summary": "Revision previa",
                    "observations": [{"elemento": "C-202", "titulo_ia": "Obs previa"}],
                },
            }
        ],
        seed_observations=[
            {
                "titulo_ia": "Revision cruzada del elemento C-202",
                "elemento": "C-202",
                "ubicacion": "Eje 2",
                "memoria_calculo": "30x60",
                "plano_cad": "30x55",
                "resumen_ia": "Hallazgo previo",
                "recomendacion_ia": "Revisar",
            }
        ],
        llm_trace_callback=traces.append,
    )

    assert result["model"] == "gpt-5.4-pro"
    assert result["resolved_model_name"] == "gpt-5.4-pro"
    assert result["provider"] == "openai"
    assert result["pairings_count"] == 1
    assert len(result["observations"]) == 2
    assert result["observations"][0]["elemento"] == "C-202"
    assert result["observations"][1]["elemento"] == "C-101"
    assert result["supplemental_context_used"] is True
    assert result["supplemental_contexts_count"] == 1
    assert len(traces) == 1
    assert traces[0]["prompt_version"] == "compare_element_pair"


def test_run_compare_review_resolves_secondary_provider_model(tmp_path, monkeypatch):
    memory_path = tmp_path / "memoria.docx"
    plan_path = tmp_path / "plano.pdf"
    memory_path.write_text("memoria", encoding="utf-8")
    plan_path.write_text("plano", encoding="utf-8")

    call_args: dict[str, str] = {}

    def fake_call_llm(prompt, model, provider, base_url="", num_predict=0, num_ctx=0):
        call_args["model"] = model
        call_args["provider"] = provider
        return '{"observaciones":[{"titulo_ia":"Obs C-101","elemento":"C-101"}]}'

    monkeypatch.setattr(
        "luna.compare_review_runtime._compare_hooks",
        lambda: {
            "extract_document_text": lambda path: f"contenido de {path.name}",
            "pick_llm_backend": lambda: ("openai", "http://backend", ["gpt-5.4-pro", "llm2::deepseek-reasoner"]),
            "select_best_available_model": lambda models, modo_rapido=False: "gpt-5.4-pro",
            "select_premium_validation_model": lambda models, fallback_model="": fallback_model,
            "split_text_sections": lambda text, label, target_chars=0: [{"title": label, "content": text}],
            "select_relevant_memory_sections": lambda sections, max_sections: sections,
            "build_element_pairings": lambda memory_sections, plan_sections, max_pairs=0: [
                {"element": "C-101", "memory_section": memory_sections[0], "plan_sections": plan_sections}
            ],
            "build_element_pair_prompt": lambda project_name, pairing: "prompt",
            "select_plan_context": lambda memory_section, plan_sections, max_sections=3: "context",
            "build_chunk_prompt": lambda project_name, memory_section, plan_context: "chunk-prompt",
            "call_llm": fake_call_llm,
            "parse_observations": lambda raw: [{"titulo_ia": "Obs C-101", "elemento": "C-101"}],
            "prepare_final_observations": lambda items: items,
            "apply_pairing_context": lambda items, pairing: items,
            "needs_review_pass": lambda observations: False,
            "build_review_prompt": lambda project_name, docs, observations, max_chars=None: "review",
            "summarize_document_understanding": lambda content, label: f"Resumen {label}",
            "max_chars_per_doc": 5000,
        },
    )

    traces: list[dict] = []
    result = run_compare_review(
        "Proyecto Demo",
        [memory_path],
        [plan_path],
        modelo="deepseek-reasoner",
        proveedor="deepseek",
        modo_rapido=False,
        llm_trace_callback=traces.append,
    )

    assert call_args["model"] == "llm2::deepseek-reasoner"
    assert result["model"] == "llm2::deepseek-reasoner"
    assert result["resolved_model_name"] == "deepseek-reasoner"
    assert result["provider"] == "deepseek"
    assert traces[0]["model_name"] == "deepseek-reasoner"
    assert traces[0]["provider"] == "deepseek"


def test_run_compare_review_uses_structured_vlm_pairing(tmp_path, monkeypatch):
    memory_path = tmp_path / "memoria.docx"
    plan_path = tmp_path / "plano.pdf"
    memory_path.write_text("memoria", encoding="utf-8")
    plan_path.write_text("plano", encoding="utf-8")

    crop_path = tmp_path / "artifacts" / "plano__d001.png"

    monkeypatch.setattr(
        "luna.compare_review_runtime._compare_hooks",
        lambda: {
            "extract_document_text": lambda path: f"contenido de {path.name}",
            "pick_llm_backend": lambda: ("openai_compatible", "http://backend", ["gpt-4o"]),
            "select_best_available_model": lambda models, modo_rapido=False: "gpt-4o",
            "select_premium_validation_model": lambda models, fallback_model="": fallback_model,
            "split_text_sections": lambda text, label, target_chars=0: [{"title": label, "content": text}],
            "select_relevant_memory_sections": lambda sections, max_sections: sections,
            "build_element_pairings": lambda memory_sections, plan_sections, max_pairs=0: [],
            "build_element_pair_prompt": lambda project_name, pairing: "prompt",
            "select_plan_context": lambda memory_section, plan_sections, max_sections=3: "context",
            "build_chunk_prompt": lambda project_name, memory_section, plan_context: "chunk-prompt",
            "call_llm": lambda prompt, model, provider, base_url="", num_predict=0, num_ctx=0: '{"observaciones":[]}',
            "parse_observations": lambda raw: [
                {
                    "titulo_ia": "Revision C-101",
                    "elemento": "C-101",
                    "ubicacion": "Detalle C-101",
                    "memoria_calculo": "25x60",
                    "plano_cad": "25x50",
                    "resumen_ia": "Contraste visual",
                    "recomendacion_ia": "Corregir",
                }
            ],
            "prepare_final_observations": lambda items: items,
            "apply_pairing_context": lambda items, pairing: items,
            "needs_review_pass": lambda observations: False,
            "build_review_prompt": lambda project_name, docs, observations, max_chars=None: "review",
            "summarize_document_understanding": lambda content, label: f"Resumen {label}",
            "max_chars_per_doc": 5000,
        },
    )
    monkeypatch.setattr(
        "luna.compare_review_runtime.render_detail_crop",
        lambda source_pdf_path, detail, output_path: output_path.write_bytes(b"png") is None or True,
    )
    monkeypatch.setattr(
        "luna.compare_review_runtime.call_openai_compatible_vision",
        lambda **kwargs: '{"observaciones":[{"titulo_ia":"Revision C-101","elemento":"C-101","ubicacion":"Detalle C-101","memoria_calculo":"25x60","plano_cad":"25x50","resumen_ia":"Contraste visual","recomendacion_ia":"Corregir"}]}',
    )

    result = run_compare_review(
        "Proyecto Demo",
        [memory_path],
        [plan_path],
        modelo="gpt-4o",
        proveedor="openai",
        memory_extract_payload={
            "reviews": [
                {
                    "name": "memoria.docx",
                    "summary": "Memoria",
                    "anchors": [
                        {
                            "anchor_id": "memoria__a001",
                            "element_id": "C-101",
                            "source_kind": "table",
                            "excerpt_text": "C-101 25x60",
                            "table_text": "C-101 25x60",
                            "section_title": "CUADRO",
                        }
                    ],
                }
            ]
        },
        plan_extract_payload={
            "reviews": [
                {
                    "name": "plano.pdf",
                    "summary": "Plano",
                    "details": [
                        {
                            "detail_id": "plano__d001",
                            "detail_title": "DETALLE DE CORTE C-101",
                            "page_number": 1,
                            "element_tokens": ["C-101"],
                            "match_score": 90,
                            "source_pdf_path": str(plan_path),
                            "crop_bbox": [0, 0, 100, 100],
                        }
                    ],
                }
            ]
        },
        artifact_dir=tmp_path / "artifacts",
    )

    assert result["pairings_count"] == 1
    assert result["observations"][0]["pair_id"]
    assert result["observations"][0]["detail_title"] == "DETALLE DE CORTE C-101"
    assert result["visual_evidences"][0]["path"].endswith("plano__d001.png")
    assert result["pair_artifacts"][0]["artifact_type"] == "plan_detail_crop_png"
