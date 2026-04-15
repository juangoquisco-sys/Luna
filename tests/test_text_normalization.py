from __future__ import annotations

from luna.text_normalization import repair_text


def test_repair_text_fixes_common_utf8_mojibake():
    assert repair_text("ObservaciÃ³n tÃ©cnica") == "Observación técnica"
    assert repair_text("CorrecciÃ³n requerida") == "Corrección requerida"


def test_repair_text_preserves_clean_text():
    assert repair_text("Revision tecnica") == "Revision tecnica"