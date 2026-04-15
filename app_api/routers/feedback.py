from __future__ import annotations

from fastapi import APIRouter

from app_api.schemas import FeedbackCreate, FeedbackRecord
from app_api.services.feedback_repository import create_feedback, list_feedback

router = APIRouter()


@router.get("/status")
def status() -> dict[str, str]:
    return {"module": "feedback", "status": "ready"}


@router.get("/job/{job_id}", response_model=list[FeedbackRecord])
def feedback_by_job(job_id: str) -> list[dict]:
    return list_feedback(job_id)


@router.post("/", response_model=FeedbackRecord)
def feedback_create(payload: FeedbackCreate) -> dict:
    return create_feedback(
        job_id=payload.job_id,
        stage_name=payload.stage_name,
        reviewer_user=payload.reviewer_user,
        accepted=payload.accepted,
        score=payload.score,
        notes=payload.notes,
    )
