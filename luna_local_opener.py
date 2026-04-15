from __future__ import annotations

import os
from pathlib import Path

import uvicorn
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from luna.local_opener import ensure_allowed_path, launch_local_file, resolve_local_open_path


BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")
load_dotenv(BASE_DIR / "app" / ".env")

HOST_ROOT = str(os.getenv("LUNA_HOST_PROJECT_ROOT", "") or "").strip()
APP_HOST = os.getenv("LUNA_LOCAL_OPENER_HOST", "127.0.0.1").strip() or "127.0.0.1"
APP_PORT = int(os.getenv("LUNA_LOCAL_OPENER_PORT", "8711"))

app = FastAPI(title="LUNA Local Opener", version="1.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class OpenRequest(BaseModel):
    path: str
    app: str = "default"


@app.get("/health")
def health() -> dict[str, object]:
    return {
        "status": "ok",
        "host_root": HOST_ROOT,
        "port": APP_PORT,
    }


@app.post("/open")
def open_file(request: OpenRequest) -> dict[str, object]:
    if not HOST_ROOT:
        raise HTTPException(status_code=500, detail="LUNA_HOST_PROJECT_ROOT no esta configurado")

    try:
        resolved = resolve_local_open_path(request.path, HOST_ROOT)
        resolved = ensure_allowed_path(resolved, HOST_ROOT)
        launcher = launch_local_file(resolved, app=request.app)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"No se pudo abrir el archivo: {exc}") from exc

    return {
        "status": "ok",
        "path": str(resolved),
        "launcher": launcher,
    }


if __name__ == "__main__":
    uvicorn.run(app, host=APP_HOST, port=APP_PORT)
