from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field


class ProjectCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)


class ProjectSummary(BaseModel):
    id: int
    name: str
    created_at: datetime | None = None


class BlockCreate(BaseModel):
    project_id: int
    name: str = Field(min_length=1, max_length=255)
    created_by: str | None = None


class BlockSummary(BaseModel):
    id: int
    project_id: int
    name: str
    status: str
    active_job_id: UUID | None = None
    created_by: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    memory_files: int = 0
    plan_files: int = 0
    latest_job_status: str | None = None


class FileRegistration(BaseModel):
    block_id: int
    file_kind: str = Field(min_length=1, max_length=50)
    original_name: str = Field(min_length=1, max_length=255)
    stored_path: str = Field(min_length=1, max_length=1024)
    mime_type: str | None = None
    checksum: str | None = None
    size_bytes: int = 0


class FileRecord(BaseModel):
    id: int
    block_id: int
    file_kind: str
    original_name: str
    stored_path: str
    mime_type: str | None = None
    checksum: str | None = None
    size_bytes: int
    created_at: datetime | None = None


class JobCreate(BaseModel):
    project_id: int
    block_id: int
    requested_by: str | None = None
    job_type: str = Field(default="full_review", min_length=1, max_length=50)


class JobSummary(BaseModel):
    id: UUID
    project_id: int
    block_id: int
    requested_by: str | None = None
    job_type: str
    status: str
    current_stage: str | None = None
    progress_total: int
    error_text: str | None = None
    created_at: datetime | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None


class JobStageSummary(BaseModel):
    id: int
    job_id: UUID
    stage_name: str
    status: str
    progress: int
    progress_start: int
    progress_end: int
    queue_name: str | None = None
    worker_name: str | None = None
    retry_count: int
    log_text: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    model_provider: str | None = None
    model_name: str | None = None


class StageProgressUpdate(BaseModel):
    status: str | None = None
    progress: int | None = Field(default=None, ge=0, le=100)
    message: str | None = None


class EventRecord(BaseModel):
    id: int
    job_id: UUID
    stage_name: str | None = None
    level: str
    message: str
    payload_json: dict
    created_at: datetime | None = None


class LlmRunRecord(BaseModel):
    id: int
    job_id: UUID
    stage_name: str
    provider: str
    model_name: str
    prompt_version: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    latency_ms: int | None = None
    status: str
    created_at: datetime | None = None


class KnowledgeDocumentCreate(BaseModel):
    project_id: int | None = None
    block_id: int | None = None
    title: str = Field(min_length=1, max_length=255)
    doc_type: str = Field(min_length=1, max_length=50)
    source_type: str = Field(min_length=1, max_length=50)
    source_path: str = Field(min_length=1, max_length=1024)
    approved: bool = False
    version_label: str | None = None


class KnowledgeDocumentRecord(BaseModel):
    id: int
    project_id: int | None = None
    block_id: int | None = None
    title: str
    doc_type: str
    source_type: str
    source_path: str
    approved: bool
    version_label: str | None = None
    created_at: datetime | None = None


class FeedbackCreate(BaseModel):
    job_id: UUID
    stage_name: str = Field(min_length=1, max_length=50)
    reviewer_user: str = Field(min_length=1, max_length=120)
    accepted: bool = False
    score: float | None = None
    notes: str | None = None


class FeedbackRecord(BaseModel):
    id: int
    job_id: UUID
    stage_name: str
    reviewer_user: str
    accepted: bool
    score: float | None = None
    notes: str | None = None
    created_at: datetime | None = None


class TrainingExampleCreate(BaseModel):
    source_job_id: UUID
    stage_name: str = Field(min_length=1, max_length=50)
    input_text: str = Field(min_length=1)
    retrieved_context: str | None = None
    model_output: str | None = None
    corrected_output: str | None = None
    label_quality: str = "unreviewed"
    approved_for_training: bool = False


class TrainingExampleRecord(BaseModel):
    id: int
    source_job_id: UUID
    stage_name: str
    label_quality: str
    approved_for_training: bool
    created_at: datetime | None = None
