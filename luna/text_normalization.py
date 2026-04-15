from __future__ import annotations


_MOJIBAKE_MARKERS = ("Ã", "Â", "â", "ð", "�")
_GOOD_UNICODE_MARKERS = "áéíóúÁÉÍÓÚñÑ¿¡—“”•"


def looks_mojibake(value: str | None) -> bool:
    text = str(value or "")
    return any(marker in text for marker in _MOJIBAKE_MARKERS)


def _score_text(text: str) -> tuple[int, int, int]:
    bad_markers = sum(text.count(marker) for marker in _MOJIBAKE_MARKERS)
    good_markers = sum(text.count(marker) for marker in _GOOD_UNICODE_MARKERS)
    replacement_markers = text.count("�")
    return (bad_markers * 12 + replacement_markers * 20, -good_markers, len(text))


def repair_text(value: object) -> str:
    text = str(value or "")
    if not text:
        return ""

    candidates = [text]
    for encoding_name in ("latin-1", "cp1252"):
        try:
            candidates.append(text.encode(encoding_name).decode("utf-8"))
        except (UnicodeEncodeError, UnicodeDecodeError):
            continue

    for candidate in list(candidates):
        if not looks_mojibake(candidate):
            continue
        for encoding_name in ("latin-1", "cp1252"):
            try:
                candidates.append(candidate.encode(encoding_name).decode("utf-8"))
            except (UnicodeEncodeError, UnicodeDecodeError):
                continue

    unique_candidates: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        if candidate in seen:
            continue
        seen.add(candidate)
        unique_candidates.append(candidate)

    best = min(unique_candidates, key=_score_text)
    return best if _score_text(best) < _score_text(text) else text