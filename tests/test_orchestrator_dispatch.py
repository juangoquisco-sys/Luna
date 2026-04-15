from __future__ import annotations

from app_api.services import orchestrator
from app_api.services.queue_backend import QueueBackendError


def _stage_rows(**statuses):
    names = [
        "memory_extract",
        "memory_review",
        "plan_extract",
        "plan_review",
        "compare_review",
        "quality_gate",
        "final_report",
    ]
    return [{"stage_name": name, "status": statuses.get(name, "pending")} for name in names]


def test_dispatch_ready_stages_queues_parallel_extract_steps(monkeypatch):
    enqueued: list[dict] = []
    updates: list[tuple[str, str]] = []

    monkeypatch.setattr(orchestrator, "get_job", lambda job_id: {"id": job_id, "status": "pending"})
    monkeypatch.setattr(orchestrator, "list_job_stages", lambda job_id: _stage_rows())
    monkeypatch.setattr(
        orchestrator,
        "update_stage_progress",
        lambda job_id, stage_name, **kwargs: updates.append((stage_name, kwargs["status"])),
    )
    monkeypatch.setattr(orchestrator, "enqueue_message", lambda queue_name, payload: enqueued.append(payload) or 1)
    monkeypatch.setattr(orchestrator, "append_event", lambda *args, **kwargs: None)

    queued = orchestrator.dispatch_ready_stages("job-1", trigger="test")

    assert {item["stage_name"] for item in queued} == {"memory_extract", "plan_extract"}
    assert ("memory_extract", "queued") in updates
    assert ("plan_extract", "queued") in updates


def test_dispatch_ready_stages_waits_for_dependencies(monkeypatch):
    enqueued: list[dict] = []

    monkeypatch.setattr(orchestrator, "get_job", lambda job_id: {"id": job_id, "status": "running"})
    monkeypatch.setattr(
        orchestrator,
        "list_job_stages",
        lambda job_id: _stage_rows(
            memory_extract="completed",
            memory_review="completed",
            plan_extract="completed",
            plan_review="completed",
        ),
    )
    monkeypatch.setattr(orchestrator, "update_stage_progress", lambda *args, **kwargs: None)
    monkeypatch.setattr(orchestrator, "enqueue_message", lambda queue_name, payload: enqueued.append(payload) or 1)
    monkeypatch.setattr(orchestrator, "append_event", lambda *args, **kwargs: None)

    queued = orchestrator.dispatch_ready_stages("job-2", trigger="test")

    assert [item["stage_name"] for item in queued] == ["compare_review"]


def test_dispatch_ready_stages_reverts_pending_if_queue_is_down(monkeypatch):
    updates: list[tuple[str, str]] = []

    monkeypatch.setattr(orchestrator, "get_job", lambda job_id: {"id": job_id, "status": "pending"})
    monkeypatch.setattr(orchestrator, "list_job_stages", lambda job_id: _stage_rows())
    monkeypatch.setattr(
        orchestrator,
        "update_stage_progress",
        lambda job_id, stage_name, **kwargs: updates.append((stage_name, kwargs["status"])),
    )
    monkeypatch.setattr(
        orchestrator,
        "enqueue_message",
        lambda queue_name, payload: (_ for _ in ()).throw(QueueBackendError("redis offline")),
    )
    monkeypatch.setattr(orchestrator, "append_event", lambda *args, **kwargs: None)

    queued = orchestrator.dispatch_ready_stages("job-3", trigger="test")

    assert queued == []
    assert updates[0][1] == "queued"
    assert updates[1][1] == "pending"
