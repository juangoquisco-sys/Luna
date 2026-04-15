from __future__ import annotations

from pathlib import Path

import pytest

from luna.memory_anchor_runtime import extract_memory_anchors
from luna.plan_vector_runtime import extract_plan_details, render_detail_crop


def test_extract_memory_anchors_reads_docx_paragraphs_and_tables(tmp_path):
    docx = pytest.importorskip("docx")

    source = tmp_path / "memoria.docx"
    document = docx.Document()
    document.add_heading("CUADRO DE COLUMNAS", level=1)
    document.add_paragraph("Columna C-101 de 25x60 en eje 4.")
    table = document.add_table(rows=2, cols=2)
    table.rows[0].cells[0].text = "Elemento"
    table.rows[0].cells[1].text = "Seccion"
    table.rows[1].cells[0].text = "VP-201"
    table.rows[1].cells[1].text = "30x50"
    document.save(str(source))

    result = extract_memory_anchors(source)

    assert result["anchors_count"] >= 2
    elements = {item["element_id"] for item in result["anchors"]}
    assert "C-101" in elements
    assert "VP-201" in elements
    assert any(item["source_kind"] == "table" for item in result["anchors"])


def test_extract_plan_details_detects_vector_detail_titles_and_renders_crop(tmp_path):
    fitz = pytest.importorskip("fitz")

    source = tmp_path / "plano.pdf"
    document = fitz.open()
    page = document.new_page()
    page.insert_text((72, 72), "DETALLE DE CORTE C-101", fontsize=16)
    page.insert_text((72, 120), "C-101 25x60", fontsize=11)
    page.insert_text((72, 150), "4O5/8", fontsize=11)
    document.save(str(source))

    result = extract_plan_details(source)

    assert result["details_count"] >= 1
    detail = result["details"][0]
    assert detail["detail_title"].startswith("DETALLE DE CORTE C-101")
    assert "C-101" in detail["element_tokens"]

    crop = tmp_path / "crop.png"
    assert render_detail_crop(source, detail, crop) is True
    assert crop.exists()
