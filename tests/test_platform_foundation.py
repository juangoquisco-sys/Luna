import sys
from pathlib import Path
from datetime import datetime

import pytest

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app_api.core.settings import _resolve_db_port
from app_api.services.jobs_repository import JOB_FILE_REQUIREMENTS, _attach_policy, _summarize_stage_baselines, _validate_stage_transition
from domain.enums import STAGE_STATUS_COMPLETED, STAGE_STATUS_PENDING, STAGE_STATUS_RUNNING


def test_resolve_db_port_respects_explicit_db_port():
    assert _resolve_db_port("5432", "5434") == 5432


def test_resolve_db_port_falls_back_to_host_port_when_missing():
    assert _resolve_db_port(None, "5434") == 5434


def test_full_review_requires_memory_and_plan():
    assert JOB_FILE_REQUIREMENTS["full_review"] == ("memory", "plan")


def test_compare_cannot_start_without_review_dependencies():
    stages = [
        {"stage_name": "memory_extract", "status": STAGE_STATUS_COMPLETED},
        {"stage_name": "memory_review", "status": STAGE_STATUS_PENDING},
        {"stage_name": "plan_extract", "status": STAGE_STATUS_COMPLETED},
        {"stage_name": "plan_review", "status": STAGE_STATUS_COMPLETED},
        {"stage_name": "compare_review", "status": STAGE_STATUS_PENDING},
    ]
    with pytest.raises(ValueError):
        _validate_stage_transition(stages, "compare_review", STAGE_STATUS_RUNNING)


def test_compare_can_start_when_both_reviews_are_completed():
    stages = [
        {"stage_name": "memory_extract", "status": STAGE_STATUS_COMPLETED},
        {"stage_name": "memory_review", "status": STAGE_STATUS_COMPLETED},
        {"stage_name": "plan_extract", "status": STAGE_STATUS_COMPLETED},
        {"stage_name": "plan_review", "status": STAGE_STATUS_COMPLETED},
        {"stage_name": "compare_review", "status": STAGE_STATUS_PENDING},
    ]
    _validate_stage_transition(stages, "compare_review", STAGE_STATUS_RUNNING)


def test_attach_policy_prefers_latest_llm_run_when_present():
    enriched = _attach_policy(
        {"stage_name": "compare_review", "status": "completed"},
        {"provider": "openai", "model_name": "gpt-4.1"},
    )

    assert enriched["model_provider"] == "openai"
    assert enriched["model_name"] == "gpt-4.1"


def test_stage_baselines_prefer_block_history_and_fallback_to_project_history():
    current_job = {
        "project_id": 10,
        "block_id": 7,
        "job_type": "full_review",
        "memory_files": 1,
        "memory_size_bytes": 2_000_000,
        "plan_files": 1,
        "plan_size_bytes": 9_000_000,
    }
    raw_rows = [
        {
            "project_id": 10,
            "block_id": 7,
            "job_type": "full_review",
            "memory_files": 1,
            "memory_size_bytes": 2_000_000,
            "plan_files": 1,
            "plan_size_bytes": 9_000_000,
            "stage_name": "memory_review",
            "status": "completed",
            "observations_count": 6,
            "started_at": datetime(2026, 4, 14, 10, 0, 0),
            "finished_at": datetime(2026, 4, 14, 10, 2, 0),
        },
        {
            "project_id": 10,
            "block_id": 7,
            "job_type": "full_review",
            "memory_files": 1,
            "memory_size_bytes": 2_000_000,
            "plan_files": 1,
            "plan_size_bytes": 9_000_000,
            "stage_name": "memory_review",
            "status": "completed",
            "observations_count": 10,
            "started_at": datetime(2026, 4, 14, 11, 0, 0),
            "finished_at": datetime(2026, 4, 14, 11, 4, 0),
        },
        {
            "project_id": 10,
            "block_id": 9,
            "job_type": "full_review",
            "memory_files": 1,
            "memory_size_bytes": 2_100_000,
            "plan_files": 1,
            "plan_size_bytes": 8_500_000,
            "stage_name": "compare_review",
            "status": "completed",
            "observations_count": 4,
            "started_at": datetime(2026, 4, 14, 11, 10, 0),
            "finished_at": datetime(2026, 4, 14, 11, 15, 0),
        },
        {
            "project_id": 10,
            "block_id": 99,
            "job_type": "full_review",
            "memory_files": 3,
            "memory_size_bytes": 40_000_000,
            "plan_files": 2,
            "plan_size_bytes": 100_000_000,
            "stage_name": "final_report",
            "status": "completed",
            "observations_count": 2,
            "started_at": datetime(2026, 4, 14, 12, 0, 0),
            "finished_at": datetime(2026, 4, 14, 12, 1, 0),
        },
        {
            "project_id": 10,
            "block_id": 8,
            "job_type": "full_review",
            "memory_files": 1,
            "memory_size_bytes": 2_000_000,
            "plan_files": 1,
            "plan_size_bytes": 9_000_000,
            "stage_name": "memory_review",
            "status": "failed",
            "observations_count": None,
            "started_at": datetime(2026, 4, 14, 13, 0, 0),
            "finished_at": datetime(2026, 4, 14, 13, 1, 0),
        },
    ]

    summary = _summarize_stage_baselines(raw_rows, current_job)
    by_stage = {row["stage_name"]: row for row in summary}

    assert by_stage["memory_review"]["selected_scope"] == "block"
    assert by_stage["memory_review"]["selected_seconds"] == 180
    assert by_stage["memory_review"]["block_samples"] == 2
    assert by_stage["memory_review"]["selected_success_rate"] == 100.0
    assert by_stage["memory_review"]["selected_avg_observations"] == 8.0
    assert by_stage["compare_review"]["selected_scope"] == "profile"
    assert by_stage["compare_review"]["selected_seconds"] == 300
    assert by_stage["compare_review"]["profile_samples"] == 1
    assert by_stage["compare_review"]["selected_success_rate"] == 100.0
    assert by_stage["compare_review"]["selected_avg_observations"] == 4.0
    assert by_stage["final_report"]["selected_scope"] == "project"
    assert by_stage["final_report"]["selected_seconds"] == 60
    assert by_stage["final_report"]["selected_success_rate"] == 100.0
