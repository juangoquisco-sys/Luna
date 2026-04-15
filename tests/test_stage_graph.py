import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from domain.enums import DEFAULT_STAGE_ORDER
from domain.stage_graph import STAGE_GRAPH, build_stage_plan, stage_dependencies


def test_stage_plan_matches_default_order():
    plan = build_stage_plan()
    assert [item.name for item in plan] == DEFAULT_STAGE_ORDER


def test_compare_stage_depends_on_both_reviews():
    deps = stage_dependencies("compare_review")
    assert "memory_review" in deps
    assert "plan_review" in deps


def test_all_stage_names_are_registered():
    assert set(DEFAULT_STAGE_ORDER) == set(STAGE_GRAPH.keys())
