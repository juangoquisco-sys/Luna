from __future__ import annotations

from luna.report_runtime import generate_report_docx_bytes


def test_generate_report_docx_bytes_returns_docx_payload(monkeypatch):
    monkeypatch.setattr(
        "luna.report_runtime._report_hooks",
        lambda: {
            "build_observation_report_sections": lambda obs, source_label="": {
                "title": obs.get("titulo") or obs.get("titulo_ia") or "Obs",
                "element": obs.get("elemento") or "C-101",
                "location": obs.get("ubicacion") or "Pagina 2",
                "status": obs.get("estado") or obs.get("estado_obs") or "OBSERVACION",
                "memory": obs.get("memoria_calculo") or "25x60",
                "plan": obs.get("plano_cad") or "25x50",
                "analysis": obs.get("descripcion") or obs.get("resumen_ia") or "Analisis",
                "recommendation": obs.get("recomendacion") or obs.get("recomendacion_ia") or "Corregir",
            },
            "severity_label": {"alta": "ALTA", "media": "MEDIA", "baja": "BAJA", "critico": "CRITICO"},
        },
    )

    payload = generate_report_docx_bytes(
        project_name="Proyecto Demo",
        plan_name="plano.pdf",
        memory_name="memoria.docx",
        analysis_started_at="2026-04-14T10:00:00",
        model_name="gpt-5.4-pro",
        observations=[
            {
                "titulo_ia": "Incompatibilidad C-101",
                "elemento": "C-101",
                "ubicacion": "Pagina 2",
                "estado": "NO CONFORME",
                "memoria_calculo": "25x60",
                "plano_cad": "25x50",
                "resumen_ia": "Existe diferencia dimensional.",
                "recomendacion_ia": "Corregir antes de emitir.",
                "severidad": "alta",
            }
        ],
        evidences=[],
        reading_evidences=[
            {
                "source_kind": "memory",
                "source_file": "memoria.docx",
                "method": "word_paginated_export",
                "snippets": [{"source": "PAGINA 2", "text": "VIGA C-101 25x60"}],
            }
        ],
    )

    assert payload is not None
    assert payload[:2] == b"PK"
