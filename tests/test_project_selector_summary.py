from __future__ import annotations

import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.views_session import _build_project_selector_rows, _summarize_project_stage_labels


def test_summarize_project_stage_labels_prioritizes_error_and_running_states():
    assert _summarize_project_stage_labels(["Pendiente", "Con error"], 2) == "Con error"
    assert _summarize_project_stage_labels(["Pendiente", "En proceso"], 2) == "En proceso"


def test_summarize_project_stage_labels_handles_complete_partial_and_empty():
    assert _summarize_project_stage_labels(["Completo", "Completo"], 2) == "Completo"
    assert _summarize_project_stage_labels(["Completo", "Pendiente"], 2) == "Parcial"
    assert _summarize_project_stage_labels([], 0) == "Sin bloques"


def test_build_project_selector_rows_aggregates_block_states():
    ctx = {
        "DATA_DIR": Path("."),
        "list_project_blocks": lambda data_dir, name: [
            {"id": 1, "name": "a"},
            {"id": 2, "name": "b"},
        ]
        if name == "Usicayos"
        else [],
        "_block_stage_state_label": lambda block, kind: {
            ("a", "word"): "Completo",
            ("b", "word"): "Pendiente",
            ("a", "cad"): "Completo",
            ("b", "cad"): "Completo",
            ("a", "comparative"): "Pendiente",
            ("b", "comparative"): "Pendiente",
        }.get((block.get("name"), kind), "Pendiente"),
    }

    rows = _build_project_selector_rows(ctx, [(7, "Usicayos"), (8, "Otro")])

    assert rows == [
        {
            "project_id": 7,
            "project_name": "Usicayos",
            "owner_name": "",
            "blocks_label": "2",
            "word_label": "Parcial",
            "cad_label": "Completo",
            "comparative_label": "Pendiente",
        },
        {
            "project_id": 8,
            "project_name": "Otro",
            "owner_name": "",
            "blocks_label": "0",
            "word_label": "Sin bloques",
            "cad_label": "Sin bloques",
            "comparative_label": "Sin bloques",
        },
    ]
