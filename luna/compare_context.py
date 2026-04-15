from __future__ import annotations

from typing import Any


def _clean_text(value: object) -> str:
    return " ".join(str(value or "").split()).strip()


def _truncate_text(value: object, limit: int = 220) -> str:
    text = _clean_text(value)
    if len(text) <= limit:
        return text
    return text[: limit - 3].rstrip() + "..."


def _normalized_key(value: object) -> str:
    return "".join(ch.lower() for ch in _clean_text(value) if ch.isalnum())


def _first_text(payload: dict[str, Any], *keys: str) -> str:
    for key in keys:
        text = _clean_text(payload.get(key))
        if text:
            return text
    return ""


def _observation_key(observation: dict[str, Any]) -> str:
    parts = [
        _normalized_key(_first_text(observation, "elemento")),
        _normalized_key(_first_text(observation, "titulo_ia", "titulo")),
        _normalized_key(_first_text(observation, "ubicacion")),
        _normalized_key(_first_text(observation, "memoria_calculo")),
        _normalized_key(_first_text(observation, "plano_cad")),
    ]
    combined = "|".join(part for part in parts if part)
    if combined:
        return combined
    return _normalized_key(_first_text(observation, "resumen_ia", "descripcion", "recomendacion_ia", "recomendacion")) or "obs"


def observation_origin_key(observation: dict[str, Any]) -> str:
    return _observation_key(observation)


def _observation_score(observation: dict[str, Any]) -> int:
    score = 0
    for key_group in (
        ("titulo_ia", "titulo"),
        ("elemento",),
        ("ubicacion",),
        ("memoria_calculo",),
        ("plano_cad",),
        ("resumen_ia", "descripcion"),
        ("recomendacion_ia", "recomendacion"),
        ("estado", "estado_obs"),
    ):
        if _first_text(observation, *key_group):
            score += 1
    score += min(len(_first_text(observation, "resumen_ia", "descripcion")) // 80, 4)
    return score


def _merge_observation_fields(primary: dict[str, Any], secondary: dict[str, Any]) -> dict[str, Any]:
    merged = dict(primary)
    for key, value in secondary.items():
        current = merged.get(key)
        if current in (None, "", [], {}):
            merged[key] = value
    return merged


def merge_compare_observations(*observation_groups: list[dict[str, Any]]) -> list[dict[str, Any]]:
    merged_by_key: dict[str, dict[str, Any]] = {}
    ordered_keys: list[str] = []
    for group in observation_groups:
        for observation in group or []:
            if not isinstance(observation, dict):
                continue
            key = _observation_key(observation)
            if key not in merged_by_key:
                merged_by_key[key] = dict(observation)
                ordered_keys.append(key)
                continue

            current = merged_by_key[key]
            candidate = dict(observation)
            if _observation_score(candidate) > _observation_score(current):
                merged_by_key[key] = _merge_observation_fields(candidate, current)
            else:
                merged_by_key[key] = _merge_observation_fields(current, candidate)
    return [merged_by_key[key] for key in ordered_keys]


def build_fallback_compare_observations(
    memory_review: dict[str, Any] | None,
    plan_review: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    memory_review = memory_review or {}
    plan_review = plan_review or {}
    memory_obs = list(memory_review.get("observations", []))
    plan_obs = list(plan_review.get("observations", []))
    memory_by_key = {
        _normalized_key(_first_text(item, "elemento", "titulo_ia", "titulo", "ubicacion")): item
        for item in memory_obs
        if _normalized_key(_first_text(item, "elemento", "titulo_ia", "titulo", "ubicacion"))
    }
    plan_by_key = {
        _normalized_key(_first_text(item, "elemento", "titulo_ia", "titulo", "ubicacion")): item
        for item in plan_obs
        if _normalized_key(_first_text(item, "elemento", "titulo_ia", "titulo", "ubicacion"))
    }
    observations: list[dict[str, Any]] = []

    for key in sorted({*memory_by_key.keys(), *plan_by_key.keys()}):
        memory_item = memory_by_key.get(key)
        plan_item = plan_by_key.get(key)
        if memory_item and plan_item:
            element = _first_text(memory_item, "elemento") or _first_text(plan_item, "elemento") or key.upper()
            observations.append(
                {
                    "titulo_ia": f"Revision cruzada del elemento {element}",
                    "tipo": "compatibilizacion",
                    "severidad": _first_text(memory_item, "severidad") or _first_text(plan_item, "severidad") or "media",
                    "ubicacion": (
                        f"Memoria: {_first_text(memory_item, 'ubicacion') or '-'} / "
                        f"Plano: {_first_text(plan_item, 'ubicacion') or '-'}"
                    ),
                    "elemento": element,
                    "memoria_calculo": _first_text(memory_item, "memoria_calculo"),
                    "plano_cad": _first_text(plan_item, "plano_cad"),
                    "estado": "POR REVISAR",
                    "resumen_ia": (
                        f"El elemento {element} presenta hallazgos relevantes en revisiones previas de memoria y planos. "
                        "Se debe contrastar esta evidencia con la corrida actual de compatibilizacion para cerrar el criterio tecnico."
                    ),
                    "recomendacion_ia": (
                        "Cruzar la evidencia previa de memoria y planos con la corrida actual, verificando nomenclatura, "
                        "dimensiones, ubicacion, cortes, ejes y notas asociadas antes del cierre profesional."
                    ),
                    "memory_observation": _first_text(memory_item, "titulo_ia", "titulo"),
                    "plan_observation": _first_text(plan_item, "titulo_ia", "titulo"),
                }
            )
        elif memory_item:
            observations.append(
                {
                    **memory_item,
                    "tipo": "memoria_sin_contraste",
                    "estado": "PENDIENTE DE CONTRASTE",
                }
            )
        elif plan_item:
            observations.append(
                {
                    **plan_item,
                    "tipo": "plano_sin_contraste",
                    "estado": "PENDIENTE DE CONTRASTE",
                }
            )
    return observations


def build_compare_prompt_appendix(
    supplemental_review_payloads: list[dict[str, Any]] | None,
    *,
    max_contexts: int = 4,
    max_observations_per_context: int = 4,
    max_snippets_per_context: int = 2,
) -> str:
    contexts = supplemental_review_payloads or []
    blocks: list[str] = []
    for item in contexts[:max_contexts]:
        payload = item.get("payload") if isinstance(item, dict) else None
        if not isinstance(payload, dict) or not payload:
            continue
        label = _clean_text(item.get("label") if isinstance(item, dict) else "") or "Revision complementaria"
        lines = [f"=== CONTEXTO COMPLEMENTARIO: {label} ==="]

        summary = _truncate_text(payload.get("summary"), limit=260)
        if summary:
            lines.append(f"Resumen previo: {summary}")

        observations = [obs for obs in list(payload.get("observations", [])) if isinstance(obs, dict)]
        if observations:
            lines.append("Hallazgos previos relevantes:")
            for index, observation in enumerate(observations[:max_observations_per_context], start=1):
                element = _first_text(observation, "elemento") or "Sin elemento"
                location = _first_text(observation, "ubicacion") or "Sin ubicacion"
                memory_value = _truncate_text(_first_text(observation, "memoria_calculo"), limit=80) or "-"
                plan_value = _truncate_text(_first_text(observation, "plano_cad"), limit=80) or "-"
                description = _truncate_text(
                    _first_text(observation, "resumen_ia", "descripcion", "titulo_ia", "titulo"),
                    limit=180,
                ) or "Hallazgo sin descripcion"
                lines.append(
                    f"- {index}. Elemento: {element} | Ubicacion: {location} | "
                    f"Memoria: {memory_value} | Plano: {plan_value} | Hallazgo: {description}"
                )

        snippet_lines: list[str] = []
        for review in list(payload.get("reviews", [])):
            if len(snippet_lines) >= max_snippets_per_context:
                break
            reading_evidence = review.get("reading_evidence") or {}
            reading_clips = list(reading_evidence.get("snippets") or review.get("reading_clips") or [])
            for clip in reading_clips:
                if len(snippet_lines) >= max_snippets_per_context:
                    break
                source = _clean_text(clip.get("source") if isinstance(clip, dict) else "") or "Fragmento"
                text = _truncate_text(clip.get("text") if isinstance(clip, dict) else "", limit=180)
                if text:
                    snippet_lines.append(f"- {source}: {text}")
        if snippet_lines:
            lines.append("Recortes validados de corridas previas:")
            lines.extend(snippet_lines)
        blocks.append("\n".join(lines))

    if not blocks:
        return ""

    return (
        "CONTEXTO COMPLEMENTARIO DE CORRIDAS SELECCIONADAS:\n"
        "Usa este material como evidencia secundaria robusta. Debes contrastarlo con la corrida actual, "
        "sin copiarlo ciegamente y sin inventar datos fuera de la evidencia textual disponible.\n\n"
        + "\n\n".join(blocks)
    )


def summarize_compare_observation_origins(
    final_observations: list[dict[str, Any]] | None,
    memory_review: dict[str, Any] | None,
    plan_review: dict[str, Any] | None,
) -> dict[str, Any]:
    final_items = [item for item in (final_observations or []) if isinstance(item, dict)]
    selected_seed_observations = build_fallback_compare_observations(memory_review, plan_review)
    selected_keys = {
        observation_origin_key(item)
        for item in selected_seed_observations
        if isinstance(item, dict)
    }

    origin_by_key: dict[str, str] = {}
    from_selected = 0
    from_new = 0
    for observation in final_items:
        key = observation_origin_key(observation)
        origin = "selected_json" if key in selected_keys else "new_run"
        origin_by_key[key] = origin
        if origin == "selected_json":
            from_selected += 1
        else:
            from_new += 1

    return {
        "selected_seed_count": len(selected_seed_observations),
        "from_selected": from_selected,
        "from_new": from_new,
        "origin_by_key": origin_by_key,
        "selected_memory_observations_count": len(list((memory_review or {}).get("observations", []))),
        "selected_plan_observations_count": len(list((plan_review or {}).get("observations", []))),
    }