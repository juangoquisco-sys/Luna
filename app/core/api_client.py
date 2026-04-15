import os
from pathlib import Path
import requests as http_req
from luna import analysis_service

APP_DIR = Path(__file__).resolve().parent.parent
REPO_DIR = APP_DIR.parent
BACKEND_CONTAINER_ROOT = Path("/opt/luna")

_IA_DISPONIBLE = analysis_service.engine_available()
LUNA_API_URL = os.getenv("LUNA_API_URL", os.getenv("FLASK_API_URL", "http://localhost:8602")).rstrip("/")
OLLAMA_API_URL = os.getenv("OLLAMA_API_URL", "http://localhost:11434").rstrip("/")
LUNA_LLM_PROVIDER = os.getenv("LUNA_LLM_PROVIDER", "ollama").strip().lower()
LUNA_LLM_MODEL = os.getenv("LUNA_LLM_MODEL", "").strip()
LUNA_LLM_MODELS = [item.strip() for item in os.getenv("LUNA_LLM_MODELS", "").split(",") if item.strip()]

def backend_api_disponible() -> bool:
    try:
        response = http_req.get(f"{LUNA_API_URL}/health", timeout=1.5)
        data = response.json() if response.ok else {}
        return response.ok and bool(data.get("engine_available", False))
    except Exception:
        return False

def backend_disponible() -> bool:
    return backend_api_disponible() or _IA_DISPONIBLE

def _backend_json(method: str, path: str, payload: dict | None = None, timeout: float = 10.0) -> dict:
    response = http_req.request(method, f"{LUNA_API_URL}{path}", json=payload, timeout=timeout)
    if response.status_code >= 400:
        try:
            detail = response.json().get("detail")
        except Exception:
            detail = response.text.strip()
        raise RuntimeError(detail or f"HTTP {response.status_code}")
    return response.json()

def _backend_bytes(path: str, timeout: float = 20.0) -> bytes:
    response = http_req.get(f"{LUNA_API_URL}{path}", timeout=timeout)
    if response.status_code >= 400:
        try:
            detail = response.json().get("detail")
        except Exception:
            detail = response.text.strip()
        raise RuntimeError(detail or f"HTTP {response.status_code}")
    return response.content

def _backend_accessible_path(path: Path | None) -> str | None:
    if path is None:
        return None
    candidate = Path(path)
    try:
        resolved = candidate.resolve()
    except Exception:
        resolved = candidate

    try:
        relative = resolved.relative_to(REPO_DIR)
    except ValueError:
        return str(resolved)

    container_path = BACKEND_CONTAINER_ROOT.joinpath(*relative.parts)
    return container_path.as_posix()
