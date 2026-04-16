from __future__ import annotations

from pathlib import Path

from luna.document_review_runtime import run_document_review


def test_run_document_review_emits_llm_trace_callback(tmp_path, monkeypatch):
    doc_path = tmp_path / "memoria.docx"
    doc_path.write_text("contenido", encoding="utf-8")

    monkeypatch.setattr(
        "luna.document_review_runtime._review_hooks",
        lambda: {
            "extract_document_text": lambda path: "VIGA C-101 25x60",
            "build_reading_evidence": lambda path, text: {
                "method": "word_text_extract",
                "snippets": [{"source": "Fragmento 1", "text": "VIGA C-101 25x60"}],
            },
            "sanitize_review_source_text": lambda text: text,
            "pick_llm_backend": lambda: ("openai", "http://backend", ["gpt-5.4-pro"]),
            "select_best_available_model": lambda models, modo_rapido=True: "gpt-5.4-pro",
            "split_text_sections": lambda text, source_label, target_chars=0: [{"title": source_label, "content": text}],
            "build_document_windows": lambda text, source_label, target_chars=0: [{"title": source_label, "content": text}],
            "select_relevant_memory_sections": lambda sections, max_sections: sections,
            "estimate_single_document_target_count": lambda source_label, sections: 1,
            "prepare_final_observations": lambda items: items,
            "build_memory_internal_consistency_observations": lambda sections: [],
            "build_single_document_second_pass_prompt": lambda nombre, source_label, review_sections, observations: "prompt-doc",
            "call_llm": lambda prompt, model, provider, base_url="", num_predict=0, num_ctx=0: '{"observaciones":[{"titulo_ia":"Obs","elemento":"C-101"}]}',
            "parse_observations": lambda raw: [{"titulo_ia": "Obs", "elemento": "C-101"}],
            "inject_single_document_context": lambda items, section, source_label: items,
            "build_single_document_fallback_observations": lambda sections, source_label: [],
            "generate_marked_review_docx_bytes": lambda path, observations: None,
            "summarize_document_understanding": lambda text, source_label: "Resumen",
            "section_technical_score": lambda section: 1,
        },
    )

    traces: list[dict] = []
    result = run_document_review(doc_path, "MEMORIA: memoria.docx", llm_trace_callback=traces.append)

    assert result["model"] == "gpt-5.4-pro"
    assert result["resolved_model_name"] == "gpt-5.4-pro"
    assert result["provider"] == "openai"
    assert len(result["observations"]) == 1
    assert result["reading_evidence"]["method"] == "word_text_extract"
    assert result["reading_clips"][0]["source"] == "Fragmento 1"
    assert len(traces) == 1
    assert traces[0]["prompt_version"] == "single_document_second_pass"
    assert traces[0]["status"] == "completed"


def test_run_document_review_resolves_secondary_provider_model(tmp_path, monkeypatch):
    doc_path = tmp_path / "memoria.docx"
    doc_path.write_text("contenido", encoding="utf-8")

    call_args: dict[str, str] = {}

    def fake_call_llm(prompt, model, provider, base_url="", num_predict=0, num_ctx=0):
        call_args["model"] = model
        call_args["provider"] = provider
        return '{"observaciones":[{"titulo_ia":"Obs","elemento":"C-101"}]}'

    monkeypatch.setattr(
        "luna.document_review_runtime._review_hooks",
        lambda: {
            "extract_document_text": lambda path: "VIGA C-101 25x60",
            "build_reading_evidence": lambda path, text: {
                "method": "word_text_extract",
                "snippets": [{"source": "Fragmento 1", "text": "VIGA C-101 25x60"}],
            },
            "sanitize_review_source_text": lambda text: text,
            "pick_llm_backend": lambda: ("openai", "http://backend", ["gpt-5.4-pro", "llm2::deepseek-reasoner"]),
            "select_best_available_model": lambda models, modo_rapido=True: "gpt-5.4-pro",
            "split_text_sections": lambda text, source_label, target_chars=0: [{"title": source_label, "content": text}],
            "build_document_windows": lambda text, source_label, target_chars=0: [{"title": source_label, "content": text}],
            "select_relevant_memory_sections": lambda sections, max_sections: sections,
            "estimate_single_document_target_count": lambda source_label, sections: 1,
            "prepare_final_observations": lambda items: items,
            "build_memory_internal_consistency_observations": lambda sections: [],
            "build_single_document_second_pass_prompt": lambda nombre, source_label, review_sections, observations: "prompt-doc",
            "call_llm": fake_call_llm,
            "parse_observations": lambda raw: [{"titulo_ia": "Obs", "elemento": "C-101"}],
            "inject_single_document_context": lambda items, section, source_label: items,
            "build_single_document_fallback_observations": lambda sections, source_label: [],
            "generate_marked_review_docx_bytes": lambda path, observations: None,
            "summarize_document_understanding": lambda text, source_label: "Resumen",
            "section_technical_score": lambda section: 1,
        },
    )

    traces: list[dict] = []
    result = run_document_review(
        doc_path,
        "MEMORIA: memoria.docx",
        modelo="deepseek-reasoner",
        proveedor="deepseek",
        llm_trace_callback=traces.append,
    )

    assert call_args["model"] == "llm2::deepseek-reasoner"
    assert result["model"] == "llm2::deepseek-reasoner"
    assert result["resolved_model_name"] == "deepseek-reasoner"
    assert result["provider"] == "deepseek"
    assert traces[0]["model_name"] == "deepseek-reasoner"
    assert traces[0]["provider"] == "deepseek"


def test_run_document_review_prefers_paginated_memory_sections(tmp_path, monkeypatch):
    doc_path = tmp_path / "memoria.docx"
    doc_path.write_text("contenido", encoding="utf-8")

    captured: dict[str, object] = {}

    def fake_prompt(nombre, source_label, review_sections, observations):
        captured["titles"] = [section.get("title") for section in review_sections]
        return "prompt-doc"

    monkeypatch.setattr(
        "luna.document_review_runtime._review_hooks",
        lambda: {
            "extract_document_text": lambda path: "=== PAGINA 12 ===\nVIGA V-B-202 25x45\n=== PAGINA 19 ===\nVIGA V-B-202 25x40",
            "build_reading_evidence": lambda path, text: {"method": "word_paginated_export", "snippets": []},
            "sanitize_review_source_text": lambda text: text,
            "pick_llm_backend": lambda: ("openai", "http://backend", ["gpt-5.4-pro"]),
            "select_best_available_model": lambda models, modo_rapido=True: "gpt-5.4-pro",
            "split_text_sections": lambda text, source_label, target_chars=0: [
                {"title": "=== PAGINA 12 ===", "content": "VIGA V-B-202 25x45"},
                {"title": "=== PAGINA 19 ===", "content": "VIGA V-B-202 25x40"},
            ],
            "build_document_windows": lambda text, source_label, target_chars=0: [
                {"title": "MEMORIA - Tramo 1", "content": "VIGA V-B-202 25x45"},
            ],
            "select_relevant_memory_sections": lambda sections, max_sections: sections,
            "estimate_single_document_target_count": lambda source_label, sections: 1,
            "prepare_final_observations": lambda items: items,
            "build_memory_internal_consistency_observations": lambda sections: [],
            "build_single_document_second_pass_prompt": fake_prompt,
            "call_llm": lambda prompt, model, provider, base_url="", num_predict=0, num_ctx=0: '{"observaciones":[{"titulo_ia":"Obs","elemento":"V-B-202"}]}',
            "parse_observations": lambda raw: [{"titulo_ia": "Obs", "elemento": "V-B-202"}],
            "inject_single_document_context": lambda items, section, source_label: items,
            "build_single_document_fallback_observations": lambda sections, source_label: [],
            "generate_marked_review_docx_bytes": lambda path, observations: None,
            "summarize_document_understanding": lambda text, source_label: "Resumen",
            "section_technical_score": lambda section: 1,
        },
    )

    run_document_review(doc_path, "MEMORIA: memoria.docx")

    assert captured["titles"] == ["=== PAGINA 12 ===", "=== PAGINA 19 ==="]
