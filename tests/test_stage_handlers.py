from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from workers.common import stage_handlers


def test_memory_review_generates_real_review_artifacts(tmp_path, monkeypatch):
    memory_path = tmp_path / "memoria.docx"
    memory_path.write_text("contenido", encoding="utf-8")
    captured_call: dict[str, object] = {}

    monkeypatch.setattr(stage_handlers, "get_settings", lambda: SimpleNamespace(data_dir=tmp_path))
    monkeypatch.setattr(
        stage_handlers,
        "_latest_files",
        lambda block_id, file_kind: [
            {
                "id": 1,
                "original_name": "memoria.docx",
                "stored_path": str(memory_path),
                "mime_type": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                "size_bytes": 10,
            }
        ],
    )
    def fake_run_document_review(
        path,
        source_label,
        nombre=None,
        modelo=None,
        proveedor=None,
        modo_rapido=True,
        llm_trace_callback=None,
    ):
        captured_call.update({"modelo": modelo, "proveedor": proveedor, "modo_rapido": modo_rapido})
        return {
            "path": str(path),
            "name": path.name,
            "summary": "Resumen tecnico",
            "preview": "Vista previa",
            "chars": 100,
            "reviewed_at": "2026-04-14T10:00:00",
            "observations": [
                {
                    "titulo_ia": "Incompatibilidad C-101",
                    "elemento": "C-101",
                    "ubicacion": "Pagina 3",
                    "memoria_calculo": "25x60",
                    "plano_cad": "",
                    "severidad": "alta",
                }
            ],
            "provider": "deepseek",
            "model": "llm2::deepseek-reasoner",
            "resolved_model_name": "deepseek-reasoner",
            "warning": "",
            "marked_docx_bytes": b"docx-bytes",
            "marked_docx_name": "memoria_revisada.docx",
        }

    monkeypatch.setattr(stage_handlers, "run_document_review", fake_run_document_review)

    reports: list[tuple[int, str | None]] = []
    result = stage_handlers._memory_review({"id": "job-1", "block_id": 7}, lambda p, m: reports.append((p, m)))

    assert result.message.startswith("Revision tecnica de memoria")
    artifact_types = [item.artifact_type for item in result.artifacts]
    assert "memory_review_json" in artifact_types
    assert "memory_review_docx" in artifact_types

    payload = json.loads((tmp_path / "platform_jobs" / "job-1" / "memory_review" / "memory_review.json").read_text(encoding="utf-8"))
    assert captured_call == {"modelo": "deepseek-reasoner", "proveedor": "deepseek", "modo_rapido": False}
    assert payload["input_files_count"] == 1
    assert payload["effective_model_name"] == "deepseek-reasoner"
    assert payload["effective_provider"] == "deepseek"
    assert len(payload["reviews"]) == 1
    assert len(payload["observations"]) == 1
    assert reports[-1][0] == 92


def test_compare_review_builds_cross_source_observations(tmp_path, monkeypatch):
    monkeypatch.setattr(stage_handlers, "get_settings", lambda: SimpleNamespace(data_dir=tmp_path))
    captured_call: dict[str, object] = {}
    memory_path = tmp_path / "memoria.docx"
    plan_path = tmp_path / "plano.pdf"
    memory_path.write_text("contenido", encoding="utf-8")
    plan_path.write_text("contenido", encoding="utf-8")

    memory_dir = tmp_path / "platform_jobs" / "job-2" / "memory_review"
    plan_dir = tmp_path / "platform_jobs" / "job-2" / "plan_review"
    memory_extract_dir = tmp_path / "platform_jobs" / "job-2" / "memory_extract"
    plan_extract_dir = tmp_path / "platform_jobs" / "job-2" / "plan_extract"
    memory_dir.mkdir(parents=True, exist_ok=True)
    plan_dir.mkdir(parents=True, exist_ok=True)
    memory_extract_dir.mkdir(parents=True, exist_ok=True)
    plan_extract_dir.mkdir(parents=True, exist_ok=True)

    memory_json = memory_dir / "memory_review.json"
    plan_json = plan_dir / "plan_review.json"
    memory_extract_json = memory_extract_dir / "memory_extract.json"
    plan_extract_json = plan_extract_dir / "plan_extract.json"
    selected_memory_json = tmp_path / "selected_memory_review.json"
    selected_plan_json = tmp_path / "selected_plan_review.json"

    memory_extract_json.write_text(
        json.dumps(
            {
                "reviews": [
                    {
                        "name": "memoria.docx",
                        "summary": "Memoria indexada",
                        "anchors": [
                            {
                                "anchor_id": "memoria__a001",
                                "element_id": "C-101",
                                "source_kind": "table",
                                "excerpt_text": "C-101 | 25x60",
                                "table_text": "C-101 | 25x60",
                                "section_title": "CUADRO DE COLUMNAS",
                            }
                        ],
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    plan_extract_json.write_text(
        json.dumps(
            {
                "reviews": [
                    {
                        "name": "plano.pdf",
                        "summary": "Plano indexado",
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
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    memory_json.write_text(
        json.dumps(
            {
                "summary": "Memoria revisada",
                "reviews": [
                    {
                        "source_file": "memoria.docx",
                        "reading_evidence": {
                            "method": "word_paginated_export",
                            "snippets": [
                                {"source": "PAGINA 2", "text": "VIGA C-101 25x60"}
                            ],
                        },
                    }
                ],
                "observations": [
                    {
                        "titulo_ia": "Observacion memoria C-101",
                        "elemento": "C-101",
                        "ubicacion": "Memoria pagina 2",
                        "memoria_calculo": "25x60",
                        "plano_cad": "",
                        "severidad": "alta",
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    plan_json.write_text(
        json.dumps(
            {
                "summary": "Plano revisado",
                "reviews": [
                    {
                        "source_file": "plano.pdf",
                        "reading_evidence": {
                            "method": "dwg_autocad_capture",
                            "snippets": [
                                {"source": "LAYOUT EJE 4", "text": "C-101 25x50"}
                            ],
                        },
                    }
                ],
                "observations": [
                    {
                        "titulo_ia": "Observacion plano C-101",
                        "elemento": "C-101",
                        "ubicacion": "Plano eje 4",
                        "memoria_calculo": "",
                        "plano_cad": "25x50",
                        "severidad": "media",
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    selected_memory_json.write_text(
        json.dumps(
            {
                "summary": "Memoria seleccionada",
                "observations": [
                    {
                        "titulo_ia": "Observacion memoria C-202",
                        "elemento": "C-202",
                        "ubicacion": "Memoria pagina 6",
                        "memoria_calculo": "30x60",
                        "plano_cad": "",
                        "severidad": "alta",
                    }
                ],
                "reviews": [],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    crop_file = tmp_path / "platform_jobs" / "job-2" / "compare_review" / "plano__d001.png"
    crop_file.parent.mkdir(parents=True, exist_ok=True)
    crop_file.write_bytes(b"png")
    selected_plan_json.write_text(
        json.dumps(
            {
                "summary": "Plano seleccionado",
                "observations": [
                    {
                        "titulo_ia": "Observacion plano C-202",
                        "elemento": "C-202",
                        "ubicacion": "Plano eje 9",
                        "memoria_calculo": "",
                        "plano_cad": "30x55",
                        "severidad": "media",
                    }
                ],
                "reviews": [],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    def fake_list_job_artifacts(job_id: str, artifact_type: str | None = None):
        mapping = {
            "memory_extract_json": [{"path": str(memory_extract_json)}],
            "plan_extract_json": [{"path": str(plan_extract_json)}],
            "memory_review_json": [{"path": str(memory_json)}],
            "plan_review_json": [{"path": str(plan_json)}],
            "selected_memory_review_json": [{"path": str(selected_memory_json)}],
            "selected_plan_review_json": [{"path": str(selected_plan_json)}],
        }
        return mapping.get(artifact_type or "", [])

    monkeypatch.setattr(stage_handlers, "list_job_artifacts", fake_list_job_artifacts)
    monkeypatch.setattr(
        stage_handlers,
        "_latest_files",
        lambda block_id, file_kind: [
            {
                "id": 1 if file_kind == "memory" else 2,
                "original_name": memory_path.name if file_kind == "memory" else plan_path.name,
                "stored_path": str(memory_path if file_kind == "memory" else plan_path),
                "mime_type": "application/octet-stream",
                "size_bytes": 10,
            }
        ],
    )
    def fake_run_compare_review(
        project_name,
        memory_paths,
        plan_paths,
        modelo=None,
        proveedor=None,
        modo_rapido=False,
        supplemental_review_payloads=None,
        seed_observations=None,
        llm_trace_callback=None,
    ):
        captured_call.update(
            {
                "modelo": modelo,
                "proveedor": proveedor,
                "modo_rapido": modo_rapido,
                "supplemental_contexts_count": len(supplemental_review_payloads or []),
                "seed_observations_count": len(seed_observations or []),
            }
        )
        return {
            "pairings_count": 1,
            "documents": [{"label": "MEMORIA: memoria.docx", "summary": "Resumen"}],
            "trace": ["Elemento 1/1: C-101 -> 1 obs"],
            "provider": "openai",
            "model": "gpt-4o",
            "resolved_model_name": "gpt-4o",
            "review_model": "gpt-4o",
            "resolved_review_model_name": "gpt-4o",
            "supplemental_context_used": True,
            "supplemental_contexts_count": len(supplemental_review_payloads or []),
            "pairings": [{"pair_id": "p-1", "element": "C-101"}],
            "pair_artifacts": [
                {
                    "artifact_type": "plan_detail_crop_png",
                    "path": str(crop_file),
                    "mime_type": "image/png",
                    "meta_json": {"pair_id": "p-1", "element": "C-101", "detail_title": "DETALLE DE CORTE C-101"},
                }
            ],
            "visual_evidences": [
                {
                    "label": "DETALLE DE CORTE C-101",
                    "path": str(crop_file),
                    "kind": "plan_detail_crop",
                    "source": "plano.pdf",
                }
            ],
            "observations": [
                {
                    "titulo_ia": "Revision cruzada del elemento C-101",
                    "elemento": "C-101",
                    "ubicacion": "Memoria pagina 2 / Plano eje 4",
                    "memoria_calculo": "25x60",
                    "plano_cad": "25x50",
                    "resumen_ia": "Detalle tecnico",
                    "recomendacion_ia": "Corregir",
                }
            ],
        }

    monkeypatch.setattr(stage_handlers, "run_compare_review", fake_run_compare_review)

    reports: list[tuple[int, str | None]] = []
    result = stage_handlers._compare_review({"id": "job-2", "block_id": 7}, lambda p, m: reports.append((p, m)))

    assert result.message.startswith("Compatibilizacion completada")
    payload = json.loads((tmp_path / "platform_jobs" / "job-2" / "compare_review" / "compare_review.json").read_text(encoding="utf-8"))
    assert captured_call == {
        "modelo": "gpt-4o",
        "proveedor": "openai",
        "modo_rapido": False,
        "supplemental_contexts_count": 4,
        "seed_observations_count": 2,
    }
    assert payload["selected_memory_observations_count"] == 1
    assert payload["selected_plan_observations_count"] == 1
    assert payload["memory_observations_count"] == 1
    assert payload["plan_observations_count"] == 1
    assert payload["pairings_count"] == 1
    assert payload["runtime_provider"] == "openai"
    assert payload["runtime_model_name"] == "gpt-4o"
    assert payload["effective_model_name"] == "gpt-4o"
    assert payload["supplemental_context_used"] is True
    assert payload["supplemental_contexts_count"] == 4
    assert payload["reading_evidences_count"] == 2
    assert payload["pair_artifacts"][0]["artifact_type"] == "plan_detail_crop_png"
    assert len(payload["observations"]) == 2
    assert payload["observations"][0]["elemento"] == "C-101"
    assert payload["observations"][1]["elemento"] == "C-202"


def test_final_report_generates_docx_artifact(tmp_path, monkeypatch):
    monkeypatch.setattr(stage_handlers, "get_settings", lambda: SimpleNamespace(data_dir=tmp_path))

    compare_dir = tmp_path / "platform_jobs" / "job-3" / "compare_review"
    quality_dir = tmp_path / "platform_jobs" / "job-3" / "quality_gate"
    compare_dir.mkdir(parents=True, exist_ok=True)
    quality_dir.mkdir(parents=True, exist_ok=True)

    compare_json = compare_dir / "compare_review.json"
    quality_json = quality_dir / "quality_gate.json"

    compare_json.write_text(
        json.dumps(
            {
                "summary": "Compatibilizacion lista",
                "runtime_provider": "openai",
                "runtime_model_name": "gpt-4.1",
                "runtime_review_model_name": "gpt-4.1",
                "effective_model_name": "gpt-4.1",
                "reading_evidences": [
                    {
                        "source_kind": "memory",
                        "source_file": "memoria.docx",
                        "method": "word_paginated_export",
                        "snippets": [{"source": "PAGINA 2", "text": "VIGA C-101 25x60"}],
                    },
                    {
                        "source_kind": "plan",
                        "source_file": "plano.pdf",
                        "method": "dwg_autocad_capture",
                        "snippets": [{"source": "LAYOUT EJE 4", "text": "C-101 25x50"}],
                    },
                ],
                "observations": [
                    {
                        "titulo_ia": "Revision cruzada del elemento C-101",
                        "elemento": "C-101",
                        "ubicacion": "Pagina 2 / Eje 4",
                        "estado": "NO CONFORME",
                        "memoria_calculo": "25x60",
                        "plano_cad": "25x50",
                        "resumen_ia": "Existe diferencia dimensional.",
                        "recomendacion_ia": "Corregir antes de emitir.",
                        "severidad": "alta",
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    quality_json.write_text(
        json.dumps({"quality_status": "ok"}, ensure_ascii=False),
        encoding="utf-8",
    )

    def fake_list_job_artifacts(job_id: str, artifact_type: str | None = None):
        mapping = {
            "compare_review_json": [{"path": str(compare_json)}],
            "quality_gate_json": [{"path": str(quality_json)}],
        }
        return mapping.get(artifact_type or "", [])

    monkeypatch.setattr(stage_handlers, "list_job_artifacts", fake_list_job_artifacts)
    monkeypatch.setattr(stage_handlers, "get_project", lambda project_id: {"id": project_id, "name": "Proyecto Demo"})
    monkeypatch.setattr(stage_handlers, "get_block", lambda block_id: {"id": block_id, "name": "Bloque C"})
    monkeypatch.setattr(
        stage_handlers,
        "_latest_files",
        lambda block_id, file_kind: [
            {
                "id": 1,
                "original_name": "memoria.docx" if file_kind == "memory" else "plano.pdf",
                "stored_path": str(tmp_path / ("memoria.docx" if file_kind == "memory" else "plano.pdf")),
                "mime_type": "application/octet-stream",
                "size_bytes": 10,
            }
        ],
    )
    captured_kwargs: dict[str, object] = {}

    def fake_generate_report_docx_bytes(**kwargs):
        captured_kwargs.update(kwargs)
        return b"PK\x03\x04fake-docx"

    monkeypatch.setattr(stage_handlers, "generate_report_docx_bytes", fake_generate_report_docx_bytes)

    reports: list[tuple[int, str | None]] = []
    result = stage_handlers._final_report(
        {"id": "job-3", "project_id": 1, "block_id": 7, "created_at": "2026-04-14T10:00:00"},
        lambda p, m: reports.append((p, m)),
    )

    artifact_types = [item.artifact_type for item in result.artifacts]
    assert "final_report_json" in artifact_types
    assert "final_report_md" in artifact_types
    assert "final_report_docx" in artifact_types
    assert len(list(captured_kwargs.get("reading_evidences") or [])) == 2
    assert captured_kwargs["model_name"] == "gpt-4.1"
    report_payload = json.loads((tmp_path / "platform_jobs" / "job-3" / "final_report" / "final_report.json").read_text(encoding="utf-8"))
    assert report_payload["effective_model_name"] == "gpt-4.1"
    assert report_payload["reading_evidences_count"] == 2
    assert (tmp_path / "platform_jobs" / "job-3" / "final_report" / "Informe_job-3.docx").exists()
    assert reports[-1][0] == 96
