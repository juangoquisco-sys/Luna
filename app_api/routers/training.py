from __future__ import annotations

from fastapi import APIRouter

from app_api.schemas import TrainingExampleCreate, TrainingExampleRecord
from app_api.services.training_repository import (
    create_training_example,
    list_training_datasets,
    list_training_examples,
)

router = APIRouter()


@router.get("/status")
def status() -> dict[str, str]:
    return {"module": "training", "status": "ready"}


@router.get("/examples", response_model=list[TrainingExampleRecord])
def training_examples(stage_name: str | None = None) -> list[dict]:
    return list_training_examples(stage_name=stage_name)


@router.get("/datasets")
def training_datasets() -> dict[str, object]:
    return {"items": list_training_datasets()}


@router.post("/examples", response_model=TrainingExampleRecord)
def training_create_example(payload: TrainingExampleCreate) -> dict:
    return create_training_example(
        source_job_id=payload.source_job_id,
        stage_name=payload.stage_name,
        input_text=payload.input_text,
        retrieved_context=payload.retrieved_context,
        model_output=payload.model_output,
        corrected_output=payload.corrected_output,
        label_quality=payload.label_quality,
        approved_for_training=payload.approved_for_training,
    )
