from pathlib import Path
import sys


PROJECT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_DIR))


from luna.platform_runtime import _current_stage_snapshot, _map_platform_status
from domain.enums import JOB_STATUS_COMPLETED, JOB_STATUS_FAILED, JOB_STATUS_RUNNING


def test_platform_runtime_maps_legacy_statuses():
    assert _map_platform_status("completado", 100) == JOB_STATUS_COMPLETED
    assert _map_platform_status("error", 40) == JOB_STATUS_FAILED
    assert _map_platform_status("procesando", 5) == JOB_STATUS_RUNNING


def test_stage_snapshot_has_single_running_stage_during_processing():
    snapshot = _current_stage_snapshot(36, JOB_STATUS_RUNNING)
    running = [row for row in snapshot if row["status"] == "running"]
    completed = [row for row in snapshot if row["status"] == "completed"]
    assert len(running) == 1
    assert completed
    assert running[0]["stage_name"] == "plan_extract"


def test_stage_snapshot_completes_everything_on_finish():
    snapshot = _current_stage_snapshot(100, JOB_STATUS_COMPLETED)
    assert snapshot
    assert all(row["status"] == "completed" for row in snapshot)
