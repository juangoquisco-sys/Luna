from __future__ import annotations

import re
from pathlib import Path
from typing import Any


_ELEMENT_RE = re.compile(
    r"\b(?:VP|VS|VT|VM|VE|VR|VG|V|CT|COL|PE|ZC|C)-?[A-Z0-9]{1,4}(?:-[A-Z0-9]{1,4})?\b",
    re.IGNORECASE,
)
_DIMENSION_RE = re.compile(r"\b\d{1,3}\s*[xX]\s*\d{1,3}\b")


def _clean_text(value: str) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _normalize_element(value: str) -> str:
    return _clean_text(value).upper().replace(" ", "")


def _extract_elements(text: str) -> list[str]:
    seen: set[str] = set()
    elements: list[str] = []
    for match in _ELEMENT_RE.findall(text or ""):
        normalized = _normalize_element(match)
        if normalized and normalized not in seen:
            seen.add(normalized)
            elements.append(normalized)
    return elements


def _looks_like_heading(text: str, style_name: str = "") -> bool:
    cleaned = _clean_text(text)
    if not cleaned:
        return False
    if style_name and "heading" in style_name.lower():
        return True
    if len(cleaned) <= 90 and cleaned.upper() == cleaned and len(cleaned.split()) <= 10:
        return True
    return False


def _iter_docx_blocks(document) -> list[tuple[str, Any]]:
    try:
        from docx.document import Document as DocumentObject  # type: ignore[import-untyped]
        from docx.oxml.table import CT_Tbl  # type: ignore[import-untyped]
        from docx.oxml.text.paragraph import CT_P  # type: ignore[import-untyped]
        from docx.table import Table  # type: ignore[import-untyped]
        from docx.text.paragraph import Paragraph  # type: ignore[import-untyped]
    except Exception:
        return []

    if not isinstance(document, DocumentObject):
        return []

    blocks: list[tuple[str, Any]] = []
    for child in document.element.body.iterchildren():
        if isinstance(child, CT_P):
            blocks.append(("paragraph", Paragraph(child, document)))
        elif isinstance(child, CT_Tbl):
            blocks.append(("table", Table(child, document)))
    return blocks


def extract_memory_anchors(path: Path) -> dict[str, Any]:
    if path.suffix.lower() != ".docx":
        return {
            "path": str(path),
            "name": path.name,
            "error": "La memoria VLM v1 exige archivos .docx.",
            "anchors": [],
            "anchors_count": 0,
        }

    try:
        from docx import Document  # type: ignore[import-untyped]
    except Exception as exc:
        return {
            "path": str(path),
            "name": path.name,
            "error": f"python-docx no disponible: {exc}",
            "anchors": [],
            "anchors_count": 0,
        }

    try:
        document = Document(str(path))
    except Exception as exc:
        return {
            "path": str(path),
            "name": path.name,
            "error": f"No se pudo abrir la memoria: {exc}",
            "anchors": [],
            "anchors_count": 0,
        }

    anchors: list[dict[str, Any]] = []
    current_section = path.stem
    anchor_index = 1

    for block_kind, block in _iter_docx_blocks(document):
        if block_kind == "paragraph":
            text = _clean_text(getattr(block, "text", ""))
            if not text:
                continue
            style_name = str(getattr(getattr(block, "style", None), "name", "") or "")
            if _looks_like_heading(text, style_name):
                current_section = text[:140]
            elements = _extract_elements(text)
            if not elements:
                continue
            excerpt = text[:900]
            dimensions = _DIMENSION_RE.findall(text)
            for element in elements:
                anchors.append(
                    {
                        "anchor_id": f"{path.stem}__a{anchor_index:03d}",
                        "element_id": element,
                        "match_method": "regex_paragraph",
                        "section_title": current_section,
                        "page_hint": "",
                        "source_kind": "paragraph",
                        "excerpt_text": excerpt,
                        "table_text": "",
                        "value_tokens": sorted({_clean_text(item).upper() for item in dimensions if item}),
                    }
                )
                anchor_index += 1
            continue

        table_rows = []
        for row_index, row in enumerate(getattr(block, "rows", []), start=1):
            cells = [_clean_text(cell.text) for cell in getattr(row, "cells", [])]
            row_text = " | ".join(item for item in cells if item)
            if not row_text:
                continue
            table_rows.append(row_text)
            elements = _extract_elements(row_text)
            if not elements:
                continue
            dimensions = _DIMENSION_RE.findall(row_text)
            for element in elements:
                anchors.append(
                    {
                        "anchor_id": f"{path.stem}__a{anchor_index:03d}",
                        "element_id": element,
                        "match_method": "regex_table",
                        "section_title": current_section,
                        "page_hint": "",
                        "source_kind": "table",
                        "excerpt_text": row_text[:900],
                        "table_text": row_text[:900],
                        "table_row_index": row_index,
                        "value_tokens": sorted({_clean_text(item).upper() for item in dimensions if item}),
                    }
                )
                anchor_index += 1

    unique_elements = sorted({anchor["element_id"] for anchor in anchors})
    return {
        "path": str(path),
        "name": path.name,
        "anchors": anchors,
        "anchors_count": len(anchors),
        "elements_count": len(unique_elements),
        "elements": unique_elements,
        "summary": (
            f"Memoria indexada con {len(anchors)} anchor(s) y {len(unique_elements)} elemento(s) estructural(es)."
            if anchors
            else "Memoria sin anchors estructurales detectados."
        ),
    }
