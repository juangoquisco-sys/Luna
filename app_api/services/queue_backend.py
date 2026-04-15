from __future__ import annotations

import json
from functools import lru_cache
from typing import Any

from app_api.core.settings import get_settings
from domain.stage_graph import STAGE_GRAPH

try:
    import redis
except Exception:  # pragma: no cover - handled at runtime
    redis = None  # type: ignore[assignment]


class QueueBackendError(RuntimeError):
    """Raised when the stage queue backend is unavailable."""


def _require_redis():
    if redis is None:
        raise QueueBackendError(
            "La libreria 'redis' no esta instalada. Ejecuta pip install -r requirements.txt."
        )
    return redis


@lru_cache(maxsize=1)
def _redis_client():
    redis_module = _require_redis()
    settings = get_settings()
    return redis_module.Redis.from_url(settings.redis_url, decode_responses=True)


def queue_health() -> dict[str, Any]:
    settings = get_settings()
    try:
        client = _redis_client()
        ok = bool(client.ping())
        queue_sizes = {
            stage.queue_name: int(client.llen(stage.queue_name))
            for stage in STAGE_GRAPH.values()
        }
    except Exception as exc:
        return {
            "available": False,
            "backend": "redis",
            "redis_url": settings.redis_url,
            "error": str(exc),
        }
    return {
        "available": ok,
        "backend": "redis",
        "redis_url": settings.redis_url,
        "queues": queue_sizes,
    }


def enqueue_message(queue_name: str, payload: dict[str, Any]) -> int:
    try:
        client = _redis_client()
        return int(client.rpush(queue_name, json.dumps(payload, ensure_ascii=False)))
    except Exception as exc:  # pragma: no cover - depends on external Redis
        raise QueueBackendError(str(exc)) from exc


def dequeue_message(queue_name: str, timeout: int = 5) -> dict[str, Any] | None:
    try:
        client = _redis_client()
        row = client.blpop(queue_name, timeout=max(1, timeout))
    except Exception as exc:  # pragma: no cover - depends on external Redis
        raise QueueBackendError(str(exc)) from exc
    if not row:
        return None
    _, raw_payload = row
    if isinstance(raw_payload, bytes):
        raw_payload = raw_payload.decode("utf-8", errors="replace")
    return json.loads(raw_payload)
