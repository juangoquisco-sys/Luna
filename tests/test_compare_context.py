from pathlib import Path
import sys


PROJECT_DIR = Path(__file__).resolve().parents[1]
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

from luna.compare_context import observation_origin_key, summarize_compare_observation_origins


def test_summarize_compare_observation_origins_splits_selected_vs_new():
    selected_memory_review = {
        "observations": [
            {
                "titulo_ia": "Observacion memoria C-101",
                "elemento": "C-101",
                "ubicacion": "Memoria pagina 2",
                "memoria_calculo": "25x60",
            }
        ]
    }
    selected_plan_review = {
        "observations": [
            {
                "titulo_ia": "Observacion plano C-101",
                "elemento": "C-101",
                "ubicacion": "Plano eje 4",
                "plano_cad": "25x50",
            }
        ]
    }
    final_observations = [
        {
            "titulo_ia": "Revision cruzada del elemento C-101",
            "elemento": "C-101",
            "ubicacion": "Memoria: Memoria pagina 2 / Plano: Plano eje 4",
            "memoria_calculo": "25x60",
            "plano_cad": "25x50",
        },
        {
            "titulo_ia": "Revision cruzada del elemento C-202",
            "elemento": "C-202",
            "ubicacion": "Memoria pagina 8 / Plano eje 9",
            "memoria_calculo": "30x60",
            "plano_cad": "30x55",
        },
    ]

    summary = summarize_compare_observation_origins(
        final_observations,
        selected_memory_review,
        selected_plan_review,
    )

    assert summary["selected_seed_count"] == 1
    assert summary["from_selected"] == 1
    assert summary["from_new"] == 1
    assert summary["selected_memory_observations_count"] == 1
    assert summary["selected_plan_observations_count"] == 1
    assert summary["origin_by_key"][observation_origin_key(final_observations[0])] == "selected_json"
    assert summary["origin_by_key"][observation_origin_key(final_observations[1])] == "new_run"