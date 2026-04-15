from __future__ import annotations

from fastapi import APIRouter

from app_api.schemas import FileRecord, FileRegistration
from app_api.services.files_repository import list_block_files, register_file

router = APIRouter()


@router.get("/status")
def status() -> dict[str, str]:
    return {"module": "files", "status": "ready"}


@router.get("/blocks/{block_id}", response_model=list[FileRecord])
def files_by_block(block_id: int) -> list[dict]:
    return list_block_files(block_id)


@router.post("/", response_model=FileRecord)
def files_register(payload: FileRegistration) -> dict:
    return register_file(
        block_id=payload.block_id,
        file_kind=payload.file_kind,
        original_name=payload.original_name,
        stored_path=payload.stored_path,
        mime_type=payload.mime_type,
        checksum=payload.checksum,
        size_bytes=payload.size_bytes,
    )
