from __future__ import annotations

from fastapi import APIRouter, HTTPException

from app_api.schemas import ProjectCreate, ProjectSummary
from app_api.services.blocks_repository import list_blocks
from app_api.services.projects_repository import create_project, list_projects

router = APIRouter()


@router.get("/status")
def status() -> dict[str, str]:
    return {"module": "projects", "status": "ready"}


@router.get("/", response_model=list[ProjectSummary])
def projects_index() -> list[dict]:
    return list_projects()


@router.post("/", response_model=ProjectSummary)
def projects_create(payload: ProjectCreate) -> dict:
    try:
        return create_project(payload.name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/{project_id}/blocks")
def projects_blocks(project_id: int) -> dict[str, object]:
    return {"items": list_blocks(project_id)}
