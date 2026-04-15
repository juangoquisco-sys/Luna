from __future__ import annotations


SECONDARY_PROVIDER_NAMES = {"deepseek", "llm2", "secondary"}


def display_model_name(model_name: str | None) -> str:
    text = str(model_name or "").strip()
    return text[6:] if text.startswith("llm2::") else text


def _unique_candidates(candidates: list[str]) -> list[str]:
    unique_items: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        text = str(candidate or "").strip()
        if not text:
            continue
        key = text.casefold()
        if key in seen:
            continue
        seen.add(key)
        unique_items.append(text)
    return unique_items


def resolve_requested_model(
    available_models: list[str],
    model_name: str | None = None,
    provider_name: str | None = None,
) -> str | None:
    requested_name = str(model_name or "").strip()
    if not requested_name:
        return None

    provider_label = str(provider_name or "").strip().lower()
    base_name = display_model_name(requested_name)
    if requested_name.startswith("llm2::"):
        candidate_names = [requested_name, base_name]
    elif provider_label in SECONDARY_PROVIDER_NAMES:
        candidate_names = [f"llm2::{base_name}", base_name]
    else:
        candidate_names = [base_name, f"llm2::{base_name}"]

    available_by_name = {
        str(item).casefold(): str(item)
        for item in available_models
        if str(item).strip()
    }
    for candidate_name in _unique_candidates(candidate_names):
        matched_name = available_by_name.get(candidate_name.casefold())
        if matched_name:
            return matched_name
    return None