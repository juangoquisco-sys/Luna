from __future__ import annotations

from dataclasses import dataclass

from .enums import (
    DEFAULT_STAGE_ORDER,
    STAGE_COMPARE_REVIEW,
    STAGE_FINAL_REPORT,
    STAGE_MEMORY_EXTRACT,
    STAGE_MEMORY_REVIEW,
    STAGE_PLAN_EXTRACT,
    STAGE_PLAN_REVIEW,
    STAGE_QUALITY_GATE,
)


@dataclass(frozen=True)
class StageSpec:
    name: str
    depends_on: tuple[str, ...]
    queue_name: str
    worker_name: str
    progress_start: int
    progress_end: int


STAGE_GRAPH: dict[str, StageSpec] = {
    STAGE_MEMORY_EXTRACT: StageSpec(
        name=STAGE_MEMORY_EXTRACT,
        depends_on=(),
        queue_name="queue.memory_extract",
        worker_name="luna_worker_memory_extract",
        progress_start=0,
        progress_end=12,
    ),
    STAGE_MEMORY_REVIEW: StageSpec(
        name=STAGE_MEMORY_REVIEW,
        depends_on=(STAGE_MEMORY_EXTRACT,),
        queue_name="queue.memory_review",
        worker_name="luna_worker_memory_review",
        progress_start=12,
        progress_end=32,
    ),
    STAGE_PLAN_EXTRACT: StageSpec(
        name=STAGE_PLAN_EXTRACT,
        depends_on=(),
        queue_name="queue.plan_extract",
        worker_name="luna_worker_plan_extract",
        progress_start=0,
        progress_end=12,
    ),
    STAGE_PLAN_REVIEW: StageSpec(
        name=STAGE_PLAN_REVIEW,
        depends_on=(STAGE_PLAN_EXTRACT,),
        queue_name="queue.plan_review",
        worker_name="luna_worker_plan_review",
        progress_start=12,
        progress_end=32,
    ),
    STAGE_COMPARE_REVIEW: StageSpec(
        name=STAGE_COMPARE_REVIEW,
        depends_on=(STAGE_MEMORY_REVIEW, STAGE_PLAN_REVIEW),
        queue_name="queue.compare_review",
        worker_name="luna_worker_compare",
        progress_start=32,
        progress_end=72,
    ),
    STAGE_QUALITY_GATE: StageSpec(
        name=STAGE_QUALITY_GATE,
        depends_on=(STAGE_COMPARE_REVIEW,),
        queue_name="queue.quality_gate",
        worker_name="luna_worker_quality",
        progress_start=72,
        progress_end=88,
    ),
    STAGE_FINAL_REPORT: StageSpec(
        name=STAGE_FINAL_REPORT,
        depends_on=(STAGE_QUALITY_GATE,),
        queue_name="queue.final_report",
        worker_name="luna_worker_finalize",
        progress_start=88,
        progress_end=100,
    ),
}


def stage_dependencies(stage_name: str) -> tuple[str, ...]:
    return STAGE_GRAPH[stage_name].depends_on


def build_stage_plan() -> list[StageSpec]:
    return [STAGE_GRAPH[stage_name] for stage_name in DEFAULT_STAGE_ORDER]
