from __future__ import annotations

from fastapi import APIRouter

from app_api.schemas import KnowledgeDocumentCreate, KnowledgeDocumentRecord
from app_api.services.knowledge_repository import create_document, list_documents

router = APIRouter()


@router.get("/status")
def status() -> dict[str, str]:
    return {"module": "knowledge", "status": "ready"}


@router.get("/documents", response_model=list[KnowledgeDocumentRecord])
def knowledge_documents(project_id: int | None = None, block_id: int | None = None) -> list[dict]:
    return list_documents(project_id=project_id, block_id=block_id)


@router.post("/documents", response_model=KnowledgeDocumentRecord)
def knowledge_create_document(payload: KnowledgeDocumentCreate) -> dict:
    return create_document(
        title=payload.title,
        doc_type=payload.doc_type,
        source_type=payload.source_type,
        source_path=payload.source_path,
        project_id=payload.project_id,
        block_id=payload.block_id,
        approved=payload.approved,
        version_label=payload.version_label,
    )
