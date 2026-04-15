from __future__ import annotations

from fastapi import APIRouter, HTTPException

from app_api.schemas import BlockCreate, BlockSummary
from app_api.services.blocks_repository import create_block, get_block, list_blocks

router = APIRouter()


@router.get("/status")
def status() -> dict[str, str]:
    return {"module": "blocks", "status": "ready"}


@router.get("/project/{project_id}", response_model=list[BlockSummary])
def blocks_by_project(project_id: int) -> list[dict]:
    return list_blocks(project_id)


@router.get("/{block_id}", response_model=BlockSummary | None)
def block_detail(block_id: int) -> dict | None:
    block = get_block(block_id)
    if block is None:
        raise HTTPException(status_code=404, detail=f"Bloque {block_id} no encontrado.")
    return block


@router.post("/", response_model=BlockSummary)
def blocks_create(payload: BlockCreate) -> dict:
    try:
        return create_block(payload.project_id, payload.name, payload.created_by)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
