from __future__ import annotations

import io
import tempfile
import zipfile
from pathlib import Path

from luna.report_runtime import generate_report_docx_bytes


def test_generate_report_docx_bytes_returns_docx_payload(monkeypatch):
    monkeypatch.setattr(
        "luna.report_runtime._report_hooks",
        lambda: {
            "build_observation_report_sections": lambda obs, source_label="": {
                "title": obs.get("titulo") or obs.get("titulo_ia") or "Obs",
                "element": obs.get("elemento") or "C-101",
                "location": obs.get("ubicacion") or "Pagina 2",
                "page_reference": obs.get("pagina_referencia") or "",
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


def test_generate_report_docx_bytes_embeds_observation_visual_image(monkeypatch):
    monkeypatch.setattr(
        "luna.report_runtime._report_hooks",
        lambda: {
            "build_observation_report_sections": lambda obs, source_label="": {
                "title": obs.get("titulo") or obs.get("titulo_ia") or "Obs",
                "element": obs.get("elemento") or "C-101",
                "location": obs.get("ubicacion") or "Pagina 2",
                "page_reference": obs.get("pagina_referencia") or "",
                "status": obs.get("estado") or obs.get("estado_obs") or "OBSERVACION",
                "memory": obs.get("memoria_calculo") or "25x60",
                "plan": obs.get("plano_cad") or "25x50",
                "analysis": obs.get("descripcion") or obs.get("resumen_ia") or "Analisis",
                "recommendation": obs.get("recomendacion") or obs.get("recomendacion_ia") or "Corregir",
            },
            "severity_label": {"alta": "ALTA", "media": "MEDIA", "baja": "BAJA", "critico": "CRITICO"},
        },
    )

    try:
        from PIL import Image
    except ImportError:
        return

    with tempfile.TemporaryDirectory() as tmp_dir:
        image_path = Path(tmp_dir) / "visual.png"
        Image.new("RGB", (400, 220), color=(240, 248, 255)).save(image_path)

        payload = generate_report_docx_bytes(
            project_name="Proyecto Demo",
            plan_name="",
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
                    "resumen_ia": "Existe diferencia dimensional.",
                    "recomendacion_ia": "Corregir antes de emitir.",
                    "severidad": "alta",
                    "_visual_evidence_path": str(image_path),
                    "_visual_evidence_label": "Observacion 01 - Pagina 2",
                    "_visual_evidence_kind": "page_capture",
                }
            ],
            evidences=[],
            reading_evidences=[],
        )

    assert payload is not None
    with zipfile.ZipFile(io.BytesIO(payload)) as docx_zip:
        media_files = [name for name in docx_zip.namelist() if name.startswith("word/media/")]
    assert media_files


def test_generate_report_docx_bytes_uses_memory_only_copy_for_memory_scope(monkeypatch):
    monkeypatch.setattr(
        "luna.report_runtime._report_hooks",
        lambda: {
            "build_observation_report_sections": lambda obs, source_label="": {
                "title": obs.get("titulo") or obs.get("titulo_ia") or "Obs",
                "element": obs.get("elemento") or "C-101",
                "location": obs.get("ubicacion") or "Pagina 2",
                "page_reference": obs.get("pagina_referencia") or "",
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
        plan_name="",
        memory_name="memoria.docx",
        analysis_started_at="2026-04-14T10:00:00",
        model_name="gpt-5.4-pro",
        observations=[
            {
                "titulo_ia": "Inconsistencia de cuantias",
                "elemento": "Viga V-101",
                "ubicacion": "Pagina 2",
                "pagina_referencia": "Pagina 2",
                "estado": "NO CONFORME",
                "memoria_calculo": "Cuantia maxima 0.025",
                "plano_cad": "No deberia aparecer",
                "resumen_ia": "Existe contradiccion dentro del documento.",
                "recomendacion_ia": "Corregir la memoria.",
                "severidad": "alta",
            }
        ],
        evidences=[],
        reading_evidences=[],
        report_scope="memory",
    )

    assert payload is not None
    with zipfile.ZipFile(io.BytesIO(payload)) as docx_zip:
        document_xml = docx_zip.read("word/document.xml").decode("utf-8", errors="ignore")

    assert "INFORME DE REVISION DE MEMORIA" in document_xml
    assert "Observaciones Tecnicas de la Memoria de Calculo" in document_xml
    assert "PLANO / CAD" not in document_xml
    assert "INFORME DE COMPATIBILIZACION" not in document_xml
    assert "Plano CAD / Evidencia" not in document_xml
    assert "Pagina de referencia:" in document_xml
    assert "Pagina 2" in document_xml


def test_generate_report_docx_bytes_skips_reference_card_image(monkeypatch):
    monkeypatch.setattr(
        "luna.report_runtime._report_hooks",
        lambda: {
            "build_observation_report_sections": lambda obs, source_label="": {
                "title": obs.get("titulo") or obs.get("titulo_ia") or "Obs",
                "element": obs.get("elemento") or "C-101",
                "location": obs.get("ubicacion") or "Pagina 2",
                "page_reference": obs.get("pagina_referencia") or "",
                "status": obs.get("estado") or obs.get("estado_obs") or "OBSERVACION",
                "memory": obs.get("memoria_calculo") or "25x60",
                "plan": obs.get("plano_cad") or "25x50",
                "analysis": obs.get("descripcion") or obs.get("resumen_ia") or "Analisis",
                "recommendation": obs.get("recomendacion") or obs.get("recomendacion_ia") or "Corregir",
            },
            "severity_label": {"alta": "ALTA", "media": "MEDIA", "baja": "BAJA", "critico": "CRITICO"},
        },
    )

    try:
        from PIL import Image
    except ImportError:
        return

    with tempfile.TemporaryDirectory() as tmp_dir:
        image_path = Path(tmp_dir) / "card.png"
        Image.new("RGB", (400, 220), color=(240, 248, 255)).save(image_path)

        payload = generate_report_docx_bytes(
            project_name="Proyecto Demo",
            plan_name="",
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
                    "resumen_ia": "Existe diferencia dimensional.",
                    "recomendacion_ia": "Corregir antes de emitir.",
                    "severidad": "alta",
                    "_visual_evidence_path": str(image_path),
                    "_visual_evidence_label": "Observacion 01 - Pagina 2",
                    "_visual_evidence_kind": "reference_card",
                }
            ],
            evidences=[],
            reading_evidences=[],
            report_scope="memory",
        )

    assert payload is not None
    with zipfile.ZipFile(io.BytesIO(payload)) as docx_zip:
        media_files = [name for name in docx_zip.namelist() if name.startswith("word/media/")]
        document_xml = docx_zip.read("word/document.xml").decode("utf-8", errors="ignore")

    assert not media_files
    assert "Referencia visual: Observacion 01 - Pagina 2" in document_xml
