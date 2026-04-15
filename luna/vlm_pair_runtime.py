from __future__ import annotations

import base64
import os
import re
from pathlib import Path
from typing import Any

import requests


def _clean_text(value: str) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _normalize(value: str) -> str:
    return _clean_text(value).upper().replace(" ", "")


def _anchor_priority(anchor: dict[str, Any]) -> tuple[int, int]:
    return (
        1 if str(anchor.get("source_kind") or "") == "table" else 0,
        len(str(anchor.get("table_text") or anchor.get("excerpt_text") or "")),
    )


def flatten_memory_anchors(payload: dict[str, Any] | None) -> list[dict[str, Any]]:
    anchors: list[dict[str, Any]] = []
    if not payload:
        return anchors
    for review in list(payload.get("reviews", [])):
        for anchor in list(review.get("anchors", [])):
            if anchor:
                anchors.append(dict(anchor))
    for anchor in list(payload.get("anchors", [])):
        if anchor:
            anchors.append(dict(anchor))
    return anchors


def flatten_plan_details(payload: dict[str, Any] | None) -> list[dict[str, Any]]:
    details: list[dict[str, Any]] = []
    if not payload:
        return details
    for review in list(payload.get("reviews", [])):
        for detail in list(review.get("details", [])):
            if detail:
                details.append(dict(detail))
    for detail in list(payload.get("details", [])):
        if detail:
            details.append(dict(detail))
    return details


def pair_memory_to_plan_details(
    memory_extract_payload: dict[str, Any] | None,
    plan_extract_payload: dict[str, Any] | None,
    *,
    max_pairs: int = 12,
) -> list[dict[str, Any]]:
    anchors = flatten_memory_anchors(memory_extract_payload)
    details = flatten_plan_details(plan_extract_payload)
    if not anchors or not details:
        return []

    best_anchor_by_element: dict[str, dict[str, Any]] = {}
    for anchor in anchors:
        element = _normalize(str(anchor.get("element_id") or ""))
        if not element:
            continue
        current = best_anchor_by_element.get(element)
        if current is None or _anchor_priority(anchor) > _anchor_priority(current):
            best_anchor_by_element[element] = anchor

    pairings: list[dict[str, Any]] = []
    for element, anchor in best_anchor_by_element.items():
        ranked_details: list[tuple[int, dict[str, Any]]] = []
        for detail in details:
            detail_tokens = {_normalize(item) for item in detail.get("element_tokens", []) if item}
            if element not in detail_tokens:
                continue
            score = int(detail.get("match_score") or 0) + 40
            if "DETALLE" in str(detail.get("detail_title") or "").upper():
                score += 10
            ranked_details.append((score, detail))
        if not ranked_details:
            continue
        ranked_details.sort(key=lambda item: item[0], reverse=True)
        best_score, best_detail = ranked_details[0]
        pairings.append(
            {
                "pair_id": f"{anchor.get('anchor_id', element)}__{best_detail.get('detail_id', 'detail')}",
                "element": element,
                "memory_anchor": anchor,
                "detail": best_detail,
                "pairing_score": best_score,
                "memory_anchor_text": str(anchor.get("table_text") or anchor.get("excerpt_text") or "").strip(),
                "detail_title": str(best_detail.get("detail_title") or "").strip(),
                "crop_path": "",
            }
        )

    pairings.sort(key=lambda item: int(item.get("pairing_score") or 0), reverse=True)
    return pairings[:max_pairs]


def build_vlm_pair_prompt(project_name: str, pairing: dict[str, Any]) -> str:
    anchor = pairing.get("memory_anchor") or {}
    detail = pairing.get("detail") or {}
    memory_text = str(pairing.get("memory_anchor_text") or anchor.get("excerpt_text") or "").strip()
    section_title = str(anchor.get("section_title") or "MEMORIA").strip()
    detail_title = str(pairing.get("detail_title") or detail.get("detail_title") or "DETALLE").strip()
    page_number = int(detail.get("page_number") or 0)
    return (
        "Eres un ingeniero estructural revisor. Debes comparar una memoria de calculo contra un detalle de plano.\n"
        "Analiza la imagen del detalle y el texto/tablas de la memoria. Devuelve solo JSON valido.\n\n"
        f"PROYECTO: {project_name}\n"
        f"ELEMENTO OBJETIVO: {pairing.get('element', '')}\n"
        f"ANCHOR MEMORIA: {anchor.get('anchor_id', '')}\n"
        f"SECCION MEMORIA: {section_title}\n"
        f"TITULO DETALLE: {detail_title}\n"
        f"PAGINA DEL PLANO: {page_number}\n\n"
        "TEXTO O TABLA ORIGINAL DE MEMORIA:\n"
        f"{memory_text[:2400]}\n\n"
        "INSTRUCCIONES:\n"
        "1. Usa la imagen para leer el detalle del plano y contrastarlo con la memoria.\n"
        "2. Reporta solo incompatibilidades, omisiones o advertencias verificables.\n"
        "3. Si no hay evidencia suficiente, devuelve una observacion de revision con severidad baja o media.\n"
        "4. Incluye el contraste textual entre memoria y plano.\n"
        "5. Devuelve maximo 2 observaciones.\n\n"
        "RESPUESTA SOLO EN JSON:\n"
        '{"observaciones":[{"elemento":"","titulo":"","tipo":"incompatibilidad|error|omision|advertencia|revision","severidad":"critico|alta|media|baja","ubicacion":"","memoria_calculo":"","plano_cad":"","estado":"NO CONFORME|OBSERVACION","descripcion":"","recomendacion":""}]}'
    )


def _join_api_url(base_url: str, path: str) -> str:
    base = (base_url or "").rstrip("/")
    return f"{base}/{path.lstrip('/')}" if base else path


def call_openai_compatible_vision(
    *,
    prompt: str,
    image_path: Path,
    model: str,
    base_url: str,
    api_key: str | None = None,
    timeout_seconds: int = 240,
) -> str:
    effective_key = str(api_key or os.getenv("LUNA_LLM_API_KEY", "")).strip()
    if not effective_key:
        raise RuntimeError("No hay API key configurada para el proveedor multimodal.")
    if not image_path.exists():
        raise RuntimeError(f"No existe la imagen del detalle: {image_path}")

    image_b64 = base64.b64encode(image_path.read_bytes()).decode("ascii")
    url = _join_api_url(base_url, "chat/completions")
    headers = {
        "Authorization": f"Bearer {effective_key}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": model,
        "messages": [
            {
                "role": "system",
                "content": "Responde exactamente segun la instruccion del usuario y devuelve JSON valido.",
            },
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/png;base64,{image_b64}"},
                    },
                ],
            },
        ],
        "temperature": 0.1,
        "max_tokens": 1200,
    }
    response = requests.post(url, headers=headers, json=payload, timeout=(30, timeout_seconds))
    response.raise_for_status()
    data = response.json()
    choices = data.get("choices") or []
    if not choices:
        return ""
    message = choices[0].get("message") or {}
    content = message.get("content", "")
    if isinstance(content, list):
        text_parts = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                text_parts.append(str(item.get("text") or ""))
        return "".join(text_parts)
    return str(content or "")
