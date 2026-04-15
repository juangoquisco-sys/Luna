from __future__ import annotations

import re
import statistics
from pathlib import Path
from typing import Any


_ELEMENT_RE = re.compile(
    r"\b(?:VP|VS|VT|VM|VE|VR|VG|V|CT|COL|PE|ZC|C)-?[A-Z0-9]{1,4}(?:-[A-Z0-9]{1,4})?\b",
    re.IGNORECASE,
)
_TITLE_KEYWORDS = ("DETALLE", "CORTE", "SECCION", "ELEVACION", "DESARROLLO")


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


def _has_title_keywords(text: str) -> bool:
    normalized = _clean_text(text).upper()
    return any(keyword in normalized for keyword in _TITLE_KEYWORDS)


def _union_bbox(items: list[tuple[float, float, float, float]]) -> tuple[float, float, float, float]:
    x0 = min(item[0] for item in items)
    y0 = min(item[1] for item in items)
    x1 = max(item[2] for item in items)
    y1 = max(item[3] for item in items)
    return (x0, y0, x1, y1)


def _build_crop_bbox(page_rect, title_bbox: tuple[float, float, float, float], font_size: float) -> tuple[float, float, float, float]:
    x0, y0, x1, y1 = title_bbox
    width_expand = max(font_size * 18.0, 180.0)
    upper_expand = max(font_size * 4.0, 32.0)
    lower_expand = max(font_size * 24.0, 280.0)
    crop_x0 = max(page_rect.x0, x0 - width_expand)
    crop_y0 = max(page_rect.y0, y0 - upper_expand)
    crop_x1 = min(page_rect.x1, x1 + width_expand)
    crop_y1 = min(page_rect.y1, y1 + lower_expand)
    return (float(crop_x0), float(crop_y0), float(crop_x1), float(crop_y1))


def extract_plan_details(path: Path) -> dict[str, Any]:
    if path.suffix.lower() != ".pdf":
        return {
            "path": str(path),
            "name": path.name,
            "error": "El plano VLM v1 exige PDF vectorial.",
            "details": [],
            "details_count": 0,
        }

    try:
        import fitz  # type: ignore[import-untyped]
    except Exception as exc:
        return {
            "path": str(path),
            "name": path.name,
            "error": f"PyMuPDF no disponible: {exc}",
            "details": [],
            "details_count": 0,
        }

    try:
        document = fitz.open(str(path))
    except Exception as exc:
        return {
            "path": str(path),
            "name": path.name,
            "error": f"No se pudo abrir el PDF del plano: {exc}",
            "details": [],
            "details_count": 0,
        }

    details: list[dict[str, Any]] = []
    detail_index = 1
    for page_number, page in enumerate(document, start=1):
        text_dict = page.get_text("dict") or {}
        font_sizes: list[float] = []
        line_entries: list[dict[str, Any]] = []

        for block in text_dict.get("blocks", []):
            for line in block.get("lines", []):
                span_texts = []
                span_boxes = []
                span_sizes = []
                for span in line.get("spans", []):
                    text = _clean_text(span.get("text", ""))
                    if not text:
                        continue
                    span_texts.append(text)
                    span_boxes.append(tuple(span.get("bbox") or (0.0, 0.0, 0.0, 0.0)))
                    try:
                        size_value = float(span.get("size") or 0.0)
                    except Exception:
                        size_value = 0.0
                    if size_value > 0:
                        span_sizes.append(size_value)
                        font_sizes.append(size_value)
                if not span_texts or not span_boxes:
                    continue
                line_entries.append(
                    {
                        "text": _clean_text(" ".join(span_texts)),
                        "bbox": _union_bbox(span_boxes),
                        "font_size": max(span_sizes) if span_sizes else 0.0,
                    }
                )

        if not line_entries:
            continue

        median_font = statistics.median(font_sizes) if font_sizes else 8.0
        title_font_floor = max(median_font * 1.2, median_font + 0.8)

        for entry in line_entries:
            text = entry["text"]
            bbox = entry["bbox"]
            font_size = float(entry["font_size"] or 0.0)
            elements = _extract_elements(text)
            if not elements:
                continue
            if "PLANTA" in text.upper() and not _has_title_keywords(text):
                continue
            keyword_hit = _has_title_keywords(text)
            if not keyword_hit and font_size < title_font_floor:
                continue

            score = 20
            if keyword_hit:
                score += 30
            if font_size >= title_font_floor:
                score += 15
            score += min(len(elements) * 5, 15)
            crop_bbox = _build_crop_bbox(page.rect, bbox, font_size or median_font)
            details.append(
                {
                    "detail_id": f"{path.stem}__d{detail_index:03d}",
                    "detail_title": text[:240],
                    "page_number": page_number,
                    "title_bbox": [round(float(item), 2) for item in bbox],
                    "title_font_size": round(font_size, 2),
                    "crop_bbox": [round(float(item), 2) for item in crop_bbox],
                    "match_score": score,
                    "element_tokens": elements,
                    "source_pdf_path": str(path),
                }
            )
            detail_index += 1

    details.sort(key=lambda item: (item.get("match_score", 0), item.get("title_font_size", 0.0)), reverse=True)
    unique_elements = sorted({token for item in details for token in item.get("element_tokens", [])})
    return {
        "path": str(path),
        "name": path.name,
        "details": details,
        "details_count": len(details),
        "elements_count": len(unique_elements),
        "elements": unique_elements,
        "summary": (
            f"Plano indexado con {len(details)} detalle(s) candidato(s) y {len(unique_elements)} elemento(s) detectado(s)."
            if details
            else "Plano sin detalles vectoriales detectados."
        ),
    }


def render_detail_crop(source_pdf_path: Path, detail: dict[str, Any], output_path: Path) -> bool:
    try:
        import fitz  # type: ignore[import-untyped]
    except Exception:
        return False

    page_number = int(detail.get("page_number") or 1)
    crop_bbox = detail.get("crop_bbox") or []
    if len(crop_bbox) != 4:
        return False

    try:
        document = fitz.open(str(source_pdf_path))
        page = document[page_number - 1]
        clip = fitz.Rect(*crop_bbox)
        pix = page.get_pixmap(matrix=fitz.Matrix(2.0, 2.0), clip=clip, alpha=False)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        pix.save(str(output_path))
        return True
    except Exception:
        return False
