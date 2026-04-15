from __future__ import annotations

import json
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any


def safe_slug(value: str, fallback: str = "item") -> str:
    cleaned = "".join(char if char.isalnum() or char in {"-", "_"} else "_" for char in (value or "").strip())
    cleaned = "_".join(part for part in cleaned.split("_") if part)
    return cleaned[:80] or fallback


def blocks_root(data_dir: Path) -> Path:
    root = data_dir / "project_analysis_blocks"
    root.mkdir(parents=True, exist_ok=True)
    return root


def project_blocks_dir(data_dir: Path, project_name: str) -> Path:
    directory = blocks_root(data_dir) / safe_slug(project_name or "proyecto")
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def block_upload_dir(upload_root: Path, project_id: int | None, block_id: str, kind: str) -> Path:
    if project_id is None:
        raise ValueError("project_id es obligatorio para guardar archivos del bloque")
    directory = upload_root / str(project_id) / "blocks" / safe_slug(block_id, "block") / kind
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def block_upload_target(upload_root: Path, project_id: int | None, block_id: str, uploaded_name: str, kind: str) -> Path:
    return block_upload_dir(upload_root, project_id, block_id, kind) / Path(uploaded_name).name


def new_block_payload(project_name: str, block_name: str) -> dict[str, Any]:
    created_at = datetime.now().isoformat(timespec="seconds")
    block_id = f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
    return {
        "block_id": block_id,
        "project_name": project_name,
        "block_name": (block_name or "").strip() or "Bloque sin nombre",
        "created_at": created_at,
        "updated_at": created_at,
        "files": {
            "word_path": "",
            "word_name": "",
            "cad_path": "",
            "cad_name": "",
        },
        "reviews": {
            "word": {},
            "cad": {},
            "comparative": {},
        },
        "review_history": {
            "word": [],
            "cad": [],
        },
        "selected_review_runs": {
            "word": "",
            "cad": "",
        },
    }


def block_file_path(data_dir: Path, project_name: str, block_id: str) -> Path:
    return project_blocks_dir(data_dir, project_name) / f"{safe_slug(block_id, 'block')}.json"


def save_project_block(data_dir: Path, project_name: str, block_data: dict[str, Any]) -> dict[str, Any]:
    payload = dict(block_data)
    payload["project_name"] = project_name
    payload["updated_at"] = datetime.now().isoformat(timespec="seconds")
    target = block_file_path(data_dir, project_name, str(payload.get("block_id") or "block"))
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return payload


def create_project_block(data_dir: Path, project_name: str, block_name: str) -> dict[str, Any]:
    payload = new_block_payload(project_name, block_name)
    return save_project_block(data_dir, project_name, payload)


def load_project_block(data_dir: Path, project_name: str, block_id: str) -> dict[str, Any] | None:
    target = block_file_path(data_dir, project_name, block_id)
    if not target.exists():
        return None
    try:
        return json.loads(target.read_text(encoding="utf-8"))
    except Exception:
        return None


def list_project_blocks(data_dir: Path, project_name: str) -> list[dict[str, Any]]:
    directory = project_blocks_dir(data_dir, project_name)
    items: list[dict[str, Any]] = []
    for path in sorted(directory.glob("*.json"), key=lambda item: item.stat().st_mtime, reverse=True):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        payload["_path"] = str(path)
        items.append(payload)
    return items


def merge_block_payload(current: dict[str, Any], updates: dict[str, Any]) -> dict[str, Any]:
    merged = dict(current)
    for key, value in updates.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = merge_block_payload(merged[key], value)
        else:
            merged[key] = value
    return merged


def update_project_block(data_dir: Path, project_name: str, block_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
    current = load_project_block(data_dir, project_name, block_id)
    if not current:
        return None
    merged = merge_block_payload(current, updates)
    return save_project_block(data_dir, project_name, merged)


def delete_project_block(data_dir: Path, project_name: str, block_id: str) -> bool:
    target = block_file_path(data_dir, project_name, block_id)
    if not target.exists():
        return False
    target.unlink()
    return True
