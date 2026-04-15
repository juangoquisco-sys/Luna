from __future__ import annotations

from fastapi import APIRouter

router = APIRouter()


@router.get("/status")
def status() -> dict[str, str]:
    return {"module": "auth", "status": "ready"}
