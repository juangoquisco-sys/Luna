import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app_api.services.orchestrator import build_default_stage_payloads
from domain.model_routing import build_model_policy_map, policy_for_stage


def test_memory_review_uses_deepseek_reasoner():
    policy = policy_for_stage("memory_review")
    assert policy.provider == "deepseek"
    assert policy.model_name == "deepseek-reasoner"


def test_compare_review_uses_gpt_54_pro():
    policy = policy_for_stage("compare_review")
    assert policy.provider == "openai"
    assert policy.model_name == "gpt-5.4-pro"


def test_default_pipeline_exposes_model_policy():
    payloads = build_default_stage_payloads("demo")
    by_stage = {item["stage_name"]: item["model_policy"] for item in payloads}
    assert by_stage["memory_review"]["model_name"] == "deepseek-reasoner"
    assert by_stage["final_report"]["model_name"] == "gpt-5.4-pro"


def test_model_policy_map_has_all_critical_stages():
    policy_map = build_model_policy_map()
    assert "memory_review" in policy_map
    assert "plan_review" in policy_map
    assert "compare_review" in policy_map
