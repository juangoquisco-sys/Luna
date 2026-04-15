from __future__ import annotations

from fastapi import FastAPI

from app_api.core.settings import get_settings
from app_api.routers.auth import router as auth_router
from app_api.routers.blocks import router as blocks_router
from app_api.routers.feedback import router as feedback_router
from app_api.routers.files import router as files_router
from app_api.routers.jobs import router as jobs_router
from app_api.routers.knowledge import router as knowledge_router
from app_api.routers.projects import router as projects_router
from app_api.routers.training import router as training_router
from app_api.services.queue_backend import queue_health
from app_api.services.schema import apply_platform_schema
from domain.model_routing import build_model_policy_map


app = FastAPI(title="LUNA Next API", version="2.0.0")

app.include_router(auth_router, prefix="/api/v2/auth", tags=["auth"])
app.include_router(projects_router, prefix="/api/v2/projects", tags=["projects"])
app.include_router(blocks_router, prefix="/api/v2/blocks", tags=["blocks"])
app.include_router(files_router, prefix="/api/v2/files", tags=["files"])
app.include_router(jobs_router, prefix="/api/v2/jobs", tags=["jobs"])
app.include_router(knowledge_router, prefix="/api/v2/knowledge", tags=["knowledge"])
app.include_router(feedback_router, prefix="/api/v2/feedback", tags=["feedback"])
app.include_router(training_router, prefix="/api/v2/training", tags=["training"])


@app.on_event("startup")
def startup() -> None:
    settings = get_settings()
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    settings.storage_dir.mkdir(parents=True, exist_ok=True)
    apply_platform_schema()


@app.get("/health")
def health() -> dict[str, object]:
    settings = get_settings()
    return {
        "status": "ok",
        "service": "luna-next-api",
        "db_host": settings.db_host,
        "db_name": settings.db_name,
        "redis_url": settings.redis_url,
        "queue": queue_health(),
        "model_policy": build_model_policy_map(),
    }
