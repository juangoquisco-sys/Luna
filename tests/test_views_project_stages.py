from __future__ import annotations

import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.views_project import _processing_stage_key, _suggest_block_stage_view


def test_processing_stage_key_prioritizes_compare_then_word_then_cad():
    assert _processing_stage_key(word_running=False, cad_running=False, compare_running=True) == "compare"
    assert _processing_stage_key(word_running=True, cad_running=True, compare_running=False) == "word"
    assert _processing_stage_key(word_running=False, cad_running=True, compare_running=False) == "cad"
    assert _processing_stage_key(word_running=False, cad_running=False, compare_running=False) is None


def test_suggest_block_stage_view_respects_current_stage_before_processing():
    assert _suggest_block_stage_view(
        "cad",
        processing_stage="compare",
        word_status="Completo",
        cad_status="Completo",
        compare_status="En proceso",
    ) == "cad"
    assert _suggest_block_stage_view(
        "",
        processing_stage="compare",
        word_status="Completo",
        cad_status="Completo",
        compare_status="En proceso",
    ) == "compare"


def test_suggest_block_stage_view_uses_current_or_first_incomplete_stage():
    assert _suggest_block_stage_view(
        "cad",
        processing_stage=None,
        word_status="Pendiente",
        cad_status="Completo",
        compare_status="Pendiente",
    ) == "cad"
    assert _suggest_block_stage_view(
        "",
        processing_stage=None,
        word_status="Completo",
        cad_status="Pendiente",
        compare_status="Pendiente",
    ) == "cad"
    assert _suggest_block_stage_view(
        "",
        processing_stage=None,
        word_status="Completo",
        cad_status="Completo",
        compare_status="Completo",
    ) == "word"
