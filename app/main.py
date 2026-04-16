# -*- coding: utf-8 -*-
"""
LUNA Frontend App - Streamlit UI
Encoding: UTF-8
"""
import sys
import os

if sys.platform == "win32":
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    stdout_reconfigure = getattr(sys.stdout, "reconfigure", None)
    if callable(stdout_reconfigure):
        stdout_reconfigure(encoding="utf-8")
    stderr_reconfigure = getattr(sys.stderr, "reconfigure", None)
    if callable(stderr_reconfigure):
        stderr_reconfigure(encoding="utf-8")

import base64
import binascii
import hashlib
import hmac
import concurrent.futures
import csv
import io
import json
import os
import secrets
import shutil
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from html import escape
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo

import psycopg
import requests as http_req
import streamlit as st
from dotenv import load_dotenv


APP_DIR = Path(__file__).resolve().parent
REPO_DIR = APP_DIR.parent
DATA_DIR = REPO_DIR / "data"
JOB_STORAGE_ROOT = DATA_DIR / "jobs"
REVIEW_DOWNLOADS_ROOT = DATA_DIR / "review_downloads"
BACKEND_CONTAINER_ROOT = Path("/opt/luna")
REVIEW_REPORT_VERSION = 2
if str(REPO_DIR) not in sys.path:
    sys.path.insert(0, str(REPO_DIR))

from luna.monitoring import (
    describe_gateway_network,
    discover_local_ipv4_networks,
    discover_mikrotik_api_computers,
    discover_mikrotik_api_networks,
    discover_mikrotik_lan_computers,
    discover_visible_network_shares,
    ingest_network_source,
    init_monitoring_db,
    load_agent_heartbeats,
    load_managed_computers,
    load_monitoring_summary,
    load_network_sources,
    load_technical_documents,
    load_workstation_activity,
    merge_lan_computers_with_agents,
    update_managed_computer_admin,
    upsert_managed_computers,
    upsert_network_source,
)
from luna import analysis_service
from luna import web_app as luna_web_app
from luna.report_runtime import generate_report_docx_bytes
from luna.project_blocks import (
    block_upload_target,
    create_project_block,
    delete_project_block,
    list_project_blocks,
    load_project_block,
    save_project_block,
    update_project_block,
    safe_slug as block_safe_slug,
)
from app.views_project import (
    render_block_analysis_workspace as _render_block_analysis_workspace_view,
    render_project_blocks_home as _render_project_blocks_home_view,
)
from app.views_session import (
    init_session_state as _init_session_state_view,
    render_login_screen as _render_login_screen_view,
    render_project_selector as _render_project_selector_view,
    render_session_topbar as _render_session_topbar_view,
)
from app.views.admin_panel import render_user_admin_panel as _render_user_admin_panel_view

# Alias de compatibilidad para utilidades y pruebas antiguas.
_wa = luna_web_app


import sqlite3

load_dotenv(APP_DIR / ".env")

UPLOAD_DIR = APP_DIR / "uploads"
UPLOAD_DIR.mkdir(exist_ok=True)
JOB_STORAGE_ROOT.mkdir(parents=True, exist_ok=True)
REVIEW_DOWNLOADS_ROOT.mkdir(parents=True, exist_ok=True)
NETWORK_SCAN_LOG_DIR = UPLOAD_DIR / "network_scan_logs"
NETWORK_SCAN_LOG_DIR.mkdir(exist_ok=True)

# Motor IA local y backend HTTP real
_IA_DISPONIBLE = analysis_service.engine_available()
LUNA_API_URL = os.getenv("LUNA_API_URL", os.getenv("FLASK_API_URL", "http://localhost:8602")).rstrip("/")
OLLAMA_API_URL = os.getenv("OLLAMA_API_URL", "http://localhost:11434").rstrip("/")
LUNA_LLM_PROVIDER = os.getenv("LUNA_LLM_PROVIDER", "ollama").strip().lower()
LUNA_LLM_MODEL = os.getenv("LUNA_LLM_MODEL", "").strip()
LUNA_LLM_MODELS = [item.strip() for item in os.getenv("LUNA_LLM_MODELS", "").split(",") if item.strip()]
DEFAULT_MIKROTIK_GATEWAY = os.getenv("MIKROTIK_GATEWAY", "172.16.10.1")
try:
    DEFAULT_MIKROTIK_LAN_PREFIX = int(os.getenv("MIKROTIK_LAN_PREFIX", "24"))
except ValueError:
    DEFAULT_MIKROTIK_LAN_PREFIX = 24
DEFAULT_MIKROTIK_API_USER = os.getenv("MIKROTIK_API_USER", "")
DEFAULT_MIKROTIK_API_PASSWORD = os.getenv("MIKROTIK_API_PASSWORD", "")
try:
    DEFAULT_MIKROTIK_API_PORT = int(os.getenv("MIKROTIK_API_PORT", "8728"))
except ValueError:
    DEFAULT_MIKROTIK_API_PORT = 8728
DEFAULT_MIKROTIK_API_SSL = os.getenv("MIKROTIK_API_SSL", "0").strip().lower() in {"1", "true", "yes", "si"}
APP_TIMEZONE = ZoneInfo(os.getenv("LUNA_APP_TIMEZONE", "America/Lima"))

st.set_page_config(page_title="LUNA", layout="wide")

REVIEW_EXECUTOR = concurrent.futures.ThreadPoolExecutor(max_workers=2)
REVIEW_FUTURES: dict[str, concurrent.futures.Future] = {}


from app.core.auth import (
    get_conn,
    _pbkdf2_iterations,
    _hash_password,
    _verify_password,
    _needs_hash_upgrade,
    create_user_account,
    get_user_by_username,
    list_users,
    update_user_access_level,
)

from app.core.auth import init_db, _crear_token_sesion, _verificar_token_sesion, _revocar_token_sesion, _has_users

from app.core.api_client import backend_api_disponible, backend_disponible, _backend_json, _backend_bytes, _backend_accessible_path

from app.core.jobs_client import load_job_observations, load_job_evidences, load_job_report_bytes, list_analysis_history, retry_analysis_job, cancel_analysis_job

from app.core.projects import (
    delete_project as delete_project_record,
    load_project_files as load_project_files_record,
    load_projects as load_projects_record,
    save_project as save_project_record,
    update_project_name as update_project_name_record,
    update_project_files as update_project_files_record,
    user_can_access_project,
)


def _current_user_id() -> int | None:
    value = st.session_state.get("usuario_id")
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _current_access_level() -> str:
    return str(st.session_state.get("access_level") or "projects").strip().lower() or "projects"


def _user_can_access_projects() -> bool:
    return _current_access_level() in {"admin", "projects"}


def _user_can_access_study() -> bool:
    return _current_access_level() in {"admin", "study"}


def _sync_logged_user(username: str | None) -> bool:
    user = get_user_by_username(str(username or "").strip())
    if not user:
        return False
    st.session_state.logged_in = True
    st.session_state.usuario = user["usuario"]
    st.session_state.usuario_id = user["id"]
    st.session_state.access_level = user["access_level"]
    return True


def save_project(nombre: str, owner_user_id: int | None = None) -> int:
    effective_owner = int(owner_user_id or _current_user_id() or 0)
    if effective_owner <= 0:
        raise PermissionError("No hay un usuario valido para crear el proyecto.")
    return save_project_record(nombre, effective_owner)


def load_projects():
    if not _user_can_access_projects():
        return []
    return load_projects_record(
        owner_user_id=_current_user_id(),
        include_all=_current_access_level() == "admin",
    )


def load_project_files(project_id: int) -> tuple[Path | None, Path | None]:
    word_path, cad_path = load_project_files_record(
        project_id,
        owner_user_id=_current_user_id(),
        include_all=_current_access_level() == "admin",
    )
    if word_path and not word_path.exists():
        word_path = None
    if cad_path and not cad_path.exists():
        cad_path = None
    return word_path, cad_path


def hydrate_project_upload_state(project_id: int) -> None:
    if _active_block_id():
        _hydrate_active_block(_current_project_block())
        return
    word_path, cad_path = load_project_files(project_id)
    st.session_state.uploaded_word_path = str(word_path) if word_path else None
    st.session_state.uploaded_cad_path = str(cad_path) if cad_path else None
    st.session_state.uploaded_word_name = word_path.name if word_path else ""
    st.session_state.uploaded_cad_name = cad_path.name if cad_path else ""
    st.session_state.uploaded_word_signature = _path_file_signature(word_path)
    st.session_state.uploaded_cad_signature = _path_file_signature(cad_path)


def update_project_files(project_id: int, word_path: Path | None, cad_path: Path | None):
    if _active_block_id():
        _sync_active_block_state()
        return
    update_project_files_record(
        project_id,
        word_path,
        cad_path,
        owner_user_id=_current_user_id(),
        include_all=_current_access_level() == "admin",
    )


def update_project_name(project_id: int, nombre: str, data_dir: Path | None = None):
    return update_project_name_record(
        project_id,
        nombre,
        owner_user_id=_current_user_id(),
        include_all=_current_access_level() == "admin",
        data_dir=data_dir,
    )


def delete_project(project_id: int, data_dir: Path | None = None, upload_root: Path | None = None) -> bool:
    return delete_project_record(
        project_id,
        owner_user_id=_current_user_id(),
        include_all=_current_access_level() == "admin",
        data_dir=data_dir,
        upload_root=upload_root,
    )


def _hash_bytes(payload: bytes) -> str:
    return hashlib.sha1(payload).hexdigest()


def _path_file_signature(path: Path | None) -> str:
    if not path or not path.exists():
        return ""
    digest = hashlib.sha1()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return f"{path.name}:{path.stat().st_size}:{digest.hexdigest()}"


def _uploaded_file_signature(uploaded_file) -> str:
    if uploaded_file is None:
        return ""
    payload = bytes(uploaded_file.getbuffer())
    size = getattr(uploaded_file, "size", len(payload))
    name = getattr(uploaded_file, "name", "")
    return f"{name}:{size}:{_hash_bytes(payload)}"


def _reset_individual_review(kind: str) -> None:
    st.session_state[f"{kind}_review"] = None
    st.session_state[f"{kind}_review_future"] = None
    st.session_state[f"{kind}_review_running"] = False
    st.session_state[f"{kind}_review_started_at"] = None
    st.session_state[f"{kind}_review_request_id"] = ""
    st.session_state[f"{kind}_review_target_path"] = ""


def _safe_slug(value: str, fallback: str = "archivo") -> str:
    cleaned = "".join(char if char.isalnum() or char in {"-", "_"} else "_" for char in (value or "").strip())
    cleaned = "_".join(part for part in cleaned.split("_") if part)
    return cleaned[:80] or fallback


def _review_timestamp(value: str | None = None) -> str:
    parsed = _normalize_review_datetime(value)
    if parsed is None:
        parsed = datetime.now(APP_TIMEZONE)
    return parsed.strftime("%Y-%m-%d_%H-%M-%S")


def _normalize_review_datetime(raw_value: object) -> datetime | None:
    raw_text = str(raw_value or "").strip()
    if not raw_text:
        return None
    try:
        parsed = datetime.fromisoformat(raw_text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(APP_TIMEZONE)


def _review_snapshot_payload(review: dict | None) -> dict:
    if not review:
        return {}

    def _sanitize(value):
        if isinstance(value, dict):
            cleaned = {}
            for key, item in value.items():
                if isinstance(item, (bytes, bytearray)):
                    continue
                cleaned[key] = _sanitize(item)
            return cleaned
        if isinstance(value, list):
            return [_sanitize(item) for item in value if not isinstance(item, (bytes, bytearray))]
        return value

    sanitized = _sanitize(dict(review))
    return sanitized if isinstance(sanitized, dict) else {}


def _ensure_review_source_archive(kind: str, review: dict, project_name: str | None) -> dict:
    if not review or review.get("error"):
        return review

    archived_path = _coerce_existing_path(review.get("source_archive_path"))
    if archived_path:
        review["source_archive_path"] = str(archived_path)
        review["source_archive_name"] = archived_path.name
        review["source_name"] = str(review.get("source_name") or archived_path.name)
        if not review.get("source_signature"):
            review["source_signature"] = _path_file_signature(archived_path)
        return review

    source_path = _coerce_existing_path(review.get("path"))
    if not source_path:
        return review

    project_dir = REVIEW_DOWNLOADS_ROOT / _review_scope_name(project_name)
    source_dir = project_dir / "sources"
    source_dir.mkdir(parents=True, exist_ok=True)
    archived_name = f"{_review_timestamp(review.get('reviewed_at'))}__{kind}__{source_path.name}"
    archived_target = source_dir / archived_name
    if not archived_target.exists():
        shutil.copy2(source_path, archived_target)

    review["source_archive_path"] = str(archived_target)
    review["source_archive_name"] = archived_target.name
    review["source_name"] = str(review.get("source_name") or source_path.name)
    review["source_signature"] = _path_file_signature(archived_target) or _path_file_signature(source_path)
    return review


def _ensure_review_json_archive(kind: str, review: dict, project_name: str | None) -> dict:
    if not review or review.get("error"):
        return review

    archived_path = _coerce_existing_path(review.get("review_json_path"))
    if archived_path:
        review["review_json_path"] = str(archived_path)
        review["review_json_name"] = archived_path.name
        return review

    if not (
        review.get("reviewed_at")
        or review.get("download_path")
        or review.get("report_download_path")
        or review.get("observations")
    ):
        return review

    project_dir = REVIEW_DOWNLOADS_ROOT / _review_scope_name(project_name)
    json_dir = project_dir / "json"
    json_dir.mkdir(parents=True, exist_ok=True)
    stem = _safe_slug(Path(str(review.get("name") or f"revision_{kind}")).stem, f"revision_{kind}")
    target = json_dir / f"{_review_timestamp(review.get('reviewed_at'))}__{kind}__{stem}.json"
    if not target.exists():
        target.write_text(
            json.dumps(_review_snapshot_payload(review), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    review["review_json_path"] = str(target)
    review["review_json_name"] = target.name
    return review


def _review_run_id(kind: str, review: dict) -> str:
    explicit = str(review.get("run_id") or review.get("request_id") or "").strip()
    if explicit:
        return explicit
    fingerprint = "|".join(
        [
            kind,
            str(review.get("reviewed_at") or review.get("started_at") or ""),
            str(review.get("source_archive_path") or review.get("path") or ""),
            str(review.get("download_path") or review.get("report_download_path") or ""),
        ]
    )
    return hashlib.sha1(fingerprint.encode("utf-8", errors="ignore")).hexdigest()


def _history_entry_effective_reviewed_at(entry: dict | None) -> str:
    payload = entry or {}
    for raw_value in (payload.get("reviewed_at"), payload.get("started_at")):
        normalized = _normalize_review_datetime(raw_value)
        if normalized is not None:
            return normalized.isoformat(timespec="seconds")

    candidate_paths = (
        payload.get("review_json_path"),
        payload.get("download_path"),
        payload.get("report_download_path"),
        payload.get("source_archive_path"),
        payload.get("source_path"),
    )
    mtimes: list[float] = []
    for raw_path in candidate_paths:
        if not raw_path:
            continue
        try:
            mtimes.append(Path(str(raw_path)).stat().st_mtime)
        except OSError:
            continue
    if mtimes:
        return datetime.fromtimestamp(max(mtimes), tz=APP_TIMEZONE).isoformat(timespec="seconds")
    return ""


def _review_snapshot_is_complete(review: dict | None) -> bool:
    payload = review or {}
    status = str(payload.get("status") or "").strip().lower()
    observations = payload.get("observations")
    has_observations = isinstance(observations, list) and len(observations) > 0
    has_finished_output = bool(payload.get("download_path") or payload.get("report_download_path") or payload.get("marked_docx_bytes"))

    if payload.get("reviewed_at") or has_observations:
        return True
    if has_finished_output and status not in {"running", "pending", "queued"}:
        return True
    return False


def _history_entry_is_placeholder(entry: dict | None) -> bool:
    payload = entry or {}
    if _review_snapshot_is_complete(payload):
        return False

    status = str(payload.get("status") or "").strip().lower()
    if status in {"running", "pending", "queued"}:
        return True

    review_json_path = _coerce_existing_path(payload.get("review_json_path"))
    if review_json_path is not None:
        try:
            review_payload = json.loads(review_json_path.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            review_payload = {}
        if isinstance(review_payload, dict) and not _review_snapshot_is_complete(review_payload):
            review_status = str(review_payload.get("status") or "").strip().lower()
            if review_status in {"running", "pending", "queued"}:
                return True

    return False


def _build_review_history_entry(
    kind: str,
    review: dict,
    fallback_source_path: str | None = None,
    fallback_source_name: str | None = None,
) -> dict | None:
    snapshot = _review_snapshot_payload(review)
    if not snapshot or snapshot.get("error"):
        return None
    if not _review_snapshot_is_complete(snapshot):
        return None

    source_path = str(snapshot.get("path") or fallback_source_path or "").strip()
    source_archive_path = str(snapshot.get("source_archive_path") or "").strip()
    resolved_source_name = (
        str(snapshot.get("source_name") or "").strip()
        or str(snapshot.get("source_archive_name") or "").strip()
        or str(fallback_source_name or "").strip()
    )
    if not resolved_source_name:
        resolved_source_name = Path(source_archive_path or source_path).name if (source_archive_path or source_path) else ""

    observations = snapshot.get("observations") or []
    reading_evidence = snapshot.get("reading_evidence") or {}
    entry = {
        "run_id": _review_run_id(kind, snapshot),
        "request_id": str(snapshot.get("request_id") or "").strip(),
        "kind": kind,
        "status": str(snapshot.get("status") or "done").strip() or "done",
        "reviewed_at": str(snapshot.get("reviewed_at") or snapshot.get("started_at") or "").strip(),
        "started_at": str(snapshot.get("started_at") or "").strip(),
        "source_path": source_path,
        "source_archive_path": source_archive_path,
        "source_name": resolved_source_name,
        "source_signature": str(snapshot.get("source_signature") or "").strip(),
        "download_path": str(snapshot.get("download_path") or "").strip(),
        "download_name": str(snapshot.get("download_name") or "").strip(),
        "report_download_path": str(snapshot.get("report_download_path") or "").strip(),
        "report_download_name": str(snapshot.get("report_download_name") or "").strip(),
        "review_json_path": str(snapshot.get("review_json_path") or "").strip(),
        "review_json_name": str(snapshot.get("review_json_name") or "").strip(),
        "observations_count": len(observations),
        "summary": str(snapshot.get("summary") or "").strip(),
        "reading_method": str(reading_evidence.get("method") or "").strip(),
        "provider": str(snapshot.get("provider") or "").strip(),
        "model_name": str(snapshot.get("resolved_model_name") or snapshot.get("model") or "").strip(),
    }
    entry["reviewed_at"] = _history_entry_effective_reviewed_at(entry)
    return entry


def _history_entry_sort_key(entry: dict) -> float:
    effective_reviewed_at = _history_entry_effective_reviewed_at(entry)
    if effective_reviewed_at:
        try:
            parsed_dt = datetime.fromisoformat(effective_reviewed_at.replace("Z", "+00:00"))
            try:
                return parsed_dt.timestamp()
            except OSError:
                epoch = datetime(1970, 1, 1, tzinfo=parsed_dt.tzinfo) if parsed_dt.tzinfo else datetime(1970, 1, 1)
                return (parsed_dt - epoch).total_seconds()
        except ValueError:
            pass
    return 0.0


def _upsert_review_history_entry(history: list[dict], entry: dict) -> list[dict]:
    run_id = str(entry.get("run_id") or "").strip()
    if not run_id:
        return list(history)
    updated: list[dict] = []
    replaced = False
    for item in history:
        if str(item.get("run_id") or "").strip() == run_id:
            updated.append({**item, **entry})
            replaced = True
        else:
            updated.append(item)
    if not replaced:
        updated.append(entry)
    return sorted(updated, key=_history_entry_sort_key, reverse=True)


def _build_review_report_bytes(review: dict, source_label: str) -> tuple[bytes | None, str]:
    observations = review.get("observations") or []
    source_is_memory = str(source_label or "").upper().startswith("MEMORIA")
    source_path = _coerce_existing_path(review.get("source_archive_path")) or _coerce_existing_path(review.get("path"))
    project_scope = st.session_state.get("proyecto_nombre") or review.get("project_name") or Path(str(review.get("name") or "revision")).stem
    visual_evidences: list[dict[str, str]] = []
    if observations:
        visual_builder = getattr(_wa, "generate_observation_visual_evidences", None)
        if callable(visual_builder):
            visual_dir = (
                REVIEW_DOWNLOADS_ROOT
                / _review_scope_name(str(project_scope))
                / "evidencias_observaciones"
                / f"{_review_timestamp(review.get('reviewed_at'))}__{'memoria' if source_is_memory else 'plano'}"
            )
            try:
                enriched_observations, visual_evidences = visual_builder(source_path, observations, visual_dir, source_label)
                observations = enriched_observations
                review["observations"] = observations
                if visual_evidences:
                    review["observation_visual_evidences"] = visual_evidences
            except Exception:
                visual_evidences = []

    reading_evidence = review.get("reading_evidence") or {}
    reading_evidences = []
    if reading_evidence or review.get("reading_clips"):
        reading_evidences.append(
            {
                "source_kind": "memory" if source_is_memory else "plan",
                "source_file": str(review.get("source_name") or review.get("name") or ""),
                "method": str(reading_evidence.get("method") or ""),
                "snippets": list(reading_evidence.get("snippets") or review.get("reading_clips") or []),
            }
        )

    payload = generate_report_docx_bytes(
        project_name=str(project_scope),
        plan_name="" if source_is_memory else str(review.get("source_name") or review.get("name") or ""),
        memory_name=str(review.get("source_name") or review.get("name") or "") if source_is_memory else "",
        analysis_started_at=str(review.get("reviewed_at") or ""),
        model_name=str(review.get("resolved_model_name") or review.get("model") or ""),
        observations=observations,
        evidences=visual_evidences,
        reading_evidences=reading_evidences,
        report_scope="memory" if source_is_memory else "plan",
    )
    if payload:
        review["report_template_version"] = REVIEW_REPORT_VERSION
        return payload, "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

    lines = [
        f"REVISION TECNICA {source_label}",
        "",
        f"Revisado: {review.get('reviewed_at', '')}",
        f"Resumen: {review.get('summary', '')}",
        "",
    ]
    for index, observation in enumerate(observations, start=1):
        lines.extend(
            [
                f"{index}. {observation.get('titulo_ia') or observation.get('titulo') or 'Observacion tecnica'}",
                f"   Elemento: {observation.get('elemento') or 'No identificado'}",
                f"   Ubicacion: {observation.get('ubicacion') or 'Sin ubicacion'}",
                f"   Evidencia memoria: {observation.get('memoria_calculo') or 'Sin dato explicito en la memoria revisada.'}",
                *([
                    f"   Evidencia plano: {observation.get('plano_cad') or 'Sin dato explicito en el plano o fuente complementaria.'}",
                ] if not source_is_memory else []),
                f"   Estado: {observation.get('estado') or observation.get('estado_obs') or 'OBSERVACION'}",
                f"   Analisis: {observation.get('resumen_ia') or observation.get('descripcion') or 'Sin analisis'}",
                f"   Correccion: {observation.get('recomendacion_ia') or observation.get('recomendacion') or 'Verificar y corregir'}",
                f"   Referencia visual: {observation.get('_visual_evidence_label') or 'No disponible'}",
                "",
            ]
        )
    return "\n".join(lines).encode("utf-8"), "text/plain"


def _ensure_review_download(kind: str, review: dict, project_name: str | None) -> dict:
    if not review or review.get("error"):
        return review
    review = _ensure_review_source_archive(kind, review, project_name)
    review = _ensure_review_json_archive(kind, review, project_name)
    if not _review_snapshot_is_complete(review):
        return review
    report_is_current = int(review.get("report_template_version") or 0) >= REVIEW_REPORT_VERSION
    if (
        review.get("download_path")
        and Path(review["download_path"]).exists()
        and (
            kind != "word"
            or (
                review.get("report_download_path")
                and Path(review["report_download_path"]).exists()
                and report_is_current
            )
        )
    ):
        return review

    payload = None
    mime = None
    file_name = ""
    if kind == "word" and review.get("marked_docx_bytes"):
        payload = review["marked_docx_bytes"]
        mime = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        file_name = review.get("marked_docx_name") or f"{_safe_slug(Path(review.get('name') or 'memoria').stem)}_revisado_ia.docx"
    else:
        payload, mime = _build_review_report_bytes(review, "MEMORIA" if kind == "word" else "PLANO CAD")
        extension = ".docx" if mime and "wordprocessingml" in mime else ".txt"
        stem = Path(review.get("name") or f"revision_{kind}").stem
        file_name = f"{_safe_slug(stem)}_{kind}_revision{extension}"

    if not payload:
        return review

    project_dir = REVIEW_DOWNLOADS_ROOT / _review_scope_name(project_name)
    project_dir.mkdir(parents=True, exist_ok=True)
    target = project_dir / f"{_review_timestamp(review.get('reviewed_at'))}__{file_name}"
    if not target.exists():
        target.write_bytes(payload)

    review["download_path"] = str(target)
    review["download_name"] = target.name
    review["download_mime"] = mime or "application/octet-stream"
    review["download_kind"] = kind

    if kind == "word":
        report_payload, report_mime = _build_review_report_bytes(review, "MEMORIA")
        if report_payload:
            report_name = f"{_safe_slug(Path(review.get('name') or 'memoria').stem)}_informe_observaciones.docx"
            report_target = project_dir / f"{_review_timestamp(review.get('reviewed_at'))}__{report_name}"
            if not report_target.exists():
                report_target.write_bytes(report_payload)
            review["report_download_path"] = str(report_target)
            review["report_download_name"] = report_target.name
            review["report_download_mime"] = report_mime or "application/octet-stream"
    review = _ensure_review_json_archive(kind, review, project_name)
    return review


def _list_review_download_history(project_name: str | None, kind: str | None = None) -> list[dict]:
    project_dir = REVIEW_DOWNLOADS_ROOT / _review_scope_name(project_name)
    if not project_dir.exists():
        return []
    items: list[dict] = []
    for path in sorted(project_dir.glob("*"), key=lambda item: item.stat().st_mtime, reverse=True):
        if not path.is_file():
            continue
        lower_name = path.name.lower()
        if kind == "word" and "__" in lower_name and "_word_" not in lower_name and "revisado_ia.docx" not in lower_name and "informe_observaciones" not in lower_name:
            continue
        if kind == "cad" and "_cad_" not in lower_name:
            continue
        items.append(
            {
                "path": str(path),
                "name": path.name,
                "label": _describe_review_download(path),
                "modified_at": datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d %H:%M"),
                "size_kb": max(1, int(path.stat().st_size / 1024)),
            }
        )
    return items


def _describe_review_download(path: Path) -> str:
    lower_name = path.name.lower()
    if "informe_observaciones" in lower_name:
        return "Informe de observaciones de incompatibilidades"
    if "revisado_ia.docx" in lower_name:
        return "Word revisado con comentarios IA"
    if "_cad_revision" in lower_name or "_cad_" in lower_name:
        return "Reporte tecnico de revision CAD"
    if "_word_revision" in lower_name or "_word_" in lower_name:
        return "Reporte tecnico de revision Word"
    return "Archivo de revision"


def _active_block_id() -> str:
    return str(st.session_state.get("active_analysis_block_id") or "").strip()


def _active_block_name() -> str:
    return str(st.session_state.get("active_analysis_block_name") or "").strip()


def _review_scope_name(project_name: str | None) -> str:
    project_scope = block_safe_slug(project_name or "proyecto")
    block_id = _active_block_id()
    if not block_id:
        return project_scope
    return f"{project_scope}__{block_safe_slug(block_id, 'block')}"


def _current_project_block() -> dict | None:
    project_name = (st.session_state.get("proyecto_nombre") or "").strip()
    block_id = _active_block_id()
    if not project_name or not block_id:
        return None
    return load_project_block(DATA_DIR, project_name, block_id)


def _coerce_existing_path(raw_value) -> Path | None:
    if not raw_value:
        return None
    candidate = Path(str(raw_value))
    if candidate.exists():
        return candidate
    return None


def _block_review_history(block_data: dict | None, kind: str) -> list[dict]:
    payload = block_data or {}
    review_history = payload.get("review_history") or {}
    history = review_history.get(kind) or []
    items = [
        item
        for item in history
        if isinstance(item, dict)
        and str(item.get("run_id") or "").strip()
        and not _history_entry_is_placeholder(item)
    ]
    return sorted(items, key=_history_entry_sort_key, reverse=True)


def _selected_review_run_id(block_data: dict | None, kind: str) -> str:
    payload = block_data or {}
    selected_review_runs = payload.get("selected_review_runs") or {}
    return str(selected_review_runs.get(kind) or "").strip()


def _resolve_selected_review_run(block_data: dict | None, kind: str) -> dict | None:
    history = _block_review_history(block_data, kind)
    if not history:
        return None
    selected_run_id = _selected_review_run_id(block_data, kind)
    for item in history:
        if str(item.get("run_id") or "").strip() == selected_run_id:
            return item
    return history[0]


def _selected_review_source_path(block_data: dict | None, kind: str) -> Path | None:
    selected = _resolve_selected_review_run(block_data, kind)
    if not selected:
        return None
    return _coerce_existing_path(selected.get("source_archive_path")) or _coerce_existing_path(selected.get("source_path"))


def _selected_review_json_path(block_data: dict | None, kind: str) -> Path | None:
    selected = _resolve_selected_review_run(block_data, kind)
    if not selected:
        return None
    archived = _coerce_existing_path(selected.get("review_json_path"))
    if archived:
        return archived

    project_name = st.session_state.get("proyecto_nombre") or ""
    ensured = _ensure_review_json_archive(kind, selected, project_name)
    archived = _coerce_existing_path(ensured.get("review_json_path"))
    if archived:
        selected["review_json_path"] = str(archived)
        selected["review_json_name"] = archived.name
    return archived


def _resolve_block_file_state(block_data: dict | None, kind: str) -> tuple[Path | None, str]:
    payload = block_data or {}
    files = payload.get("files") or {}
    reviews = payload.get("reviews") or {}
    review_payload = reviews.get(kind) or {}
    legacy_name_key = "word_file_name" if kind == "word" else "cad_file_name"
    legacy_path_key = "word_path" if kind == "word" else "cad_path"
    file_name_key = f"{kind}_name"
    file_path_key = f"{kind}_path"

    resolved_path = (
        _coerce_existing_path(files.get(file_path_key))
        or _coerce_existing_path(payload.get(legacy_path_key))
        or _coerce_existing_path(review_payload.get("path"))
    )
    resolved_name = (
        str(files.get(file_name_key) or "").strip()
        or str(payload.get(legacy_name_key) or "").strip()
        or (resolved_path.name if resolved_path else "")
    )
    return resolved_path, resolved_name


def _clear_active_block() -> None:
    st.session_state.active_analysis_block_id = ""
    st.session_state.active_analysis_block_name = ""
    st.session_state.uploaded_word_path = None
    st.session_state.uploaded_cad_path = None
    st.session_state.uploaded_word_name = ""
    st.session_state.uploaded_cad_name = ""
    st.session_state.uploaded_word_signature = ""
    st.session_state.uploaded_cad_signature = ""
    st.session_state.job_id = None
    st.session_state.analizando = False
    st.session_state.observaciones = []
    _reset_individual_review("word")
    _reset_individual_review("cad")


def _hydrate_active_block(block_data: dict | None) -> None:
    if not block_data:
        _clear_active_block()
        return

    previous_block_id = _active_block_id()
    reviews = block_data.get("reviews") or {}
    word_path, word_name = _resolve_block_file_state(block_data, "word")
    cad_path, cad_name = _resolve_block_file_state(block_data, "cad")

    st.session_state.active_analysis_block_id = str(block_data.get("block_id") or "")
    st.session_state.active_analysis_block_name = str(block_data.get("block_name") or "")
    st.session_state.uploaded_word_path = str(word_path) if word_path else None
    st.session_state.uploaded_cad_path = str(cad_path) if cad_path else None
    st.session_state.uploaded_word_name = word_name
    st.session_state.uploaded_cad_name = cad_name
    st.session_state.uploaded_word_signature = _path_file_signature(word_path)
    st.session_state.uploaded_cad_signature = _path_file_signature(cad_path)
    st.session_state.word_review = reviews.get("word") or None
    st.session_state.cad_review = reviews.get("cad") or None
    comparative = reviews.get("comparative") or {}
    st.session_state.job_id = comparative.get("job_id") or None
    st.session_state.analizando = comparative.get("status") == "running"
    st.session_state.observaciones = comparative.get("observations") or []

    hydrated_block_id = str(block_data.get("block_id") or "")
    if previous_block_id != hydrated_block_id:
        st.session_state.word_review_running = False
        st.session_state.cad_review_running = False
        st.session_state.word_review_future = None
        st.session_state.cad_review_future = None
        st.session_state.word_review_started_at = None
        st.session_state.cad_review_started_at = None
        st.session_state.word_review_request_id = ""
        st.session_state.cad_review_request_id = ""
        st.session_state.word_review_target_path = str(word_path) if word_path else ""
        st.session_state.cad_review_target_path = str(cad_path) if cad_path else ""

    word_review = reviews.get("word") or {}
    cad_review = reviews.get("cad") or {}
    if not st.session_state.get("word_review_request_id"):
        st.session_state.word_review_request_id = str(word_review.get("request_id") or "")
    if not st.session_state.get("cad_review_request_id"):
        st.session_state.cad_review_request_id = str(cad_review.get("request_id") or "")
    if not st.session_state.get("word_review_started_at"):
        st.session_state.word_review_started_at = word_review.get("started_at") or None
    if not st.session_state.get("cad_review_started_at"):
        st.session_state.cad_review_started_at = cad_review.get("started_at") or None
    if not st.session_state.get("word_review_target_path"):
        st.session_state.word_review_target_path = str(word_review.get("path") or (str(word_path) if word_path else ""))
    if not st.session_state.get("cad_review_target_path"):
        st.session_state.cad_review_target_path = str(cad_review.get("path") or (str(cad_path) if cad_path else ""))


def _set_active_block(block_data: dict) -> None:
    _hydrate_active_block(block_data)


def _sync_active_block_state() -> None:
    block = _current_project_block()
    if not block:
        return

    review_history = {
        "word": list(_block_review_history(block, "word")),
        "cad": list(_block_review_history(block, "cad")),
    }
    previous_latest_run_ids = {
        "word": str(review_history["word"][0].get("run_id") or "") if review_history["word"] else "",
        "cad": str(review_history["cad"][0].get("run_id") or "") if review_history["cad"] else "",
    }
    selected_review_runs = {
        "word": _selected_review_run_id(block, "word"),
        "cad": _selected_review_run_id(block, "cad"),
    }

    current_word_review = _review_snapshot_payload(st.session_state.get("word_review") or {})
    current_cad_review = _review_snapshot_payload(st.session_state.get("cad_review") or {})
    word_done = bool(
        current_word_review.get("download_path")
        or current_word_review.get("reviewed_at")
        or current_word_review.get("observations")
    )
    cad_done = bool(
        current_cad_review.get("download_path")
        or current_cad_review.get("reviewed_at")
        or current_cad_review.get("observations")
    )

    block["block_name"] = _active_block_name() or block.get("block_name") or "Bloque"
    block["files"] = {
        "word_path": st.session_state.get("uploaded_word_path") or "",
        "word_name": st.session_state.get("uploaded_word_name") or "",
        "cad_path": st.session_state.get("uploaded_cad_path") or "",
        "cad_name": st.session_state.get("uploaded_cad_name") or "",
    }
    block["word_path"] = block["files"]["word_path"]
    block["word_file_name"] = block["files"]["word_name"]
    block["cad_path"] = block["files"]["cad_path"]
    block["cad_file_name"] = block["files"]["cad_name"]
    block["reviews"] = {
        "word": {
            **current_word_review,
            "status": "running" if st.session_state.get("word_review_running") else (current_word_review.get("status") or ("done" if word_done else "pending")),
            "request_id": st.session_state.get("word_review_request_id") or current_word_review.get("request_id") or "",
            "started_at": st.session_state.get("word_review_started_at") or current_word_review.get("started_at") or "",
            "path": st.session_state.get("word_review_target_path") or current_word_review.get("path") or st.session_state.get("uploaded_word_path") or "",
        },
        "cad": {
            **current_cad_review,
            "status": "running" if st.session_state.get("cad_review_running") else (current_cad_review.get("status") or ("done" if cad_done else "pending")),
            "request_id": st.session_state.get("cad_review_request_id") or current_cad_review.get("request_id") or "",
            "started_at": st.session_state.get("cad_review_started_at") or current_cad_review.get("started_at") or "",
            "path": st.session_state.get("cad_review_target_path") or current_cad_review.get("path") or st.session_state.get("uploaded_cad_path") or "",
        },
        "comparative": {
            "job_id": st.session_state.get("job_id") or "",
            "status": "running" if st.session_state.get("analizando") else ("done" if st.session_state.get("observaciones") else "pending"),
            "observations_count": len(st.session_state.get("observaciones") or []),
            "observations": st.session_state.get("observaciones") or [],
            "updated_at": datetime.now().isoformat(timespec="seconds"),
        },
    }
    word_history_entry = _build_review_history_entry(
        "word",
        block["reviews"]["word"],
        block["files"]["word_path"],
        block["files"]["word_name"],
    )
    if word_history_entry:
        review_history["word"] = _upsert_review_history_entry(review_history["word"], word_history_entry)
        latest_word_run_id = str(review_history["word"][0].get("run_id") or "") if review_history["word"] else ""
        if not selected_review_runs["word"] or selected_review_runs["word"] == previous_latest_run_ids["word"]:
            selected_review_runs["word"] = latest_word_run_id

    cad_history_entry = _build_review_history_entry(
        "cad",
        block["reviews"]["cad"],
        block["files"]["cad_path"],
        block["files"]["cad_name"],
    )
    if cad_history_entry:
        review_history["cad"] = _upsert_review_history_entry(review_history["cad"], cad_history_entry)
        latest_cad_run_id = str(review_history["cad"][0].get("run_id") or "") if review_history["cad"] else ""
        if not selected_review_runs["cad"] or selected_review_runs["cad"] == previous_latest_run_ids["cad"]:
            selected_review_runs["cad"] = latest_cad_run_id

    for kind in ("word", "cad"):
        valid_run_ids = {str(item.get("run_id") or "").strip() for item in review_history[kind]}
        if selected_review_runs[kind] not in valid_run_ids:
            selected_review_runs[kind] = str(review_history[kind][0].get("run_id") or "") if review_history[kind] else ""

    block["review_history"] = review_history
    block["selected_review_runs"] = selected_review_runs
    block["word_review"] = block["reviews"]["word"]
    block["cad_review"] = block["reviews"]["cad"]
    block["comparative"] = block["reviews"]["comparative"]
    save_project_block(DATA_DIR, st.session_state.get("proyecto_nombre") or "", block)


def _render_project_breadcrumb(*parts: str) -> None:
    clean_parts = [str(part).strip() for part in parts if str(part).strip()]
    if not clean_parts:
        return
    st.markdown(f'<div class="luna-breadcrumb">{" / ".join(clean_parts)}</div>', unsafe_allow_html=True)


def _block_stage_state_label(block_data: dict | None, kind: str) -> str:
    if not block_data:
        return "Pendiente"
    reviews = block_data.get("reviews") or {}
    if kind == "comparative":
        status = str((reviews.get("comparative") or {}).get("status") or "").lower()
        if status == "running":
            return "En proceso"
        if status == "done":
            return "Completo"
        return "Pendiente"
    payload = reviews.get(kind) or {}
    status = str(payload.get("status") or "").lower()
    if status == "running":
        return "En proceso"
    if payload.get("error"):
        return "Con error"
    if payload.get("download_path") or payload.get("reviewed_at") or payload.get("observations"):
        return "Completo"
    return "Pendiente"


def _project_file_target(project_id: int, uploaded_file, kind: str) -> Path:
    block_id = _active_block_id()
    if block_id:
        return block_upload_target(UPLOAD_DIR, project_id, block_id, uploaded_file.name, kind)
    project_dir = UPLOAD_DIR / str(project_id) / kind
    project_dir.mkdir(parents=True, exist_ok=True)
    return project_dir / uploaded_file.name


def _job_storage_dir(job_id: str) -> Path:
    path = JOB_STORAGE_ROOT / job_id
    path.mkdir(parents=True, exist_ok=True)
    return path


def _archive_job_inputs(
    job_id: str,
    project_id: int | None,
    project_name: str,
    word_path: Path | None,
    cad_path: Path | None,
    model_name: str,
    modo_rapido: bool,
) -> tuple[Path | None, Path | None]:
    job_dir = _job_storage_dir(job_id)
    inputs_dir = job_dir / "inputs"
    inputs_dir.mkdir(parents=True, exist_ok=True)

    archived_word = None
    archived_cad = None
    if word_path and word_path.exists():
        archived_word = inputs_dir / f"memoria__{word_path.name}"
        shutil.copy2(word_path, archived_word)
    if cad_path and cad_path.exists():
        archived_cad = inputs_dir / f"plano__{cad_path.name}"
        shutil.copy2(cad_path, archived_cad)

    manifest = {
        "job_id": job_id,
        "project_id": project_id,
        "project_name": project_name,
        "created_at": datetime.now().isoformat(),
        "mode": {"modelo": model_name or "auto", "modo_rapido": bool(modo_rapido)},
        "source_files": {
            "memoria_original": str(word_path) if word_path else "",
            "plano_original": str(cad_path) if cad_path else "",
            "memoria_archivada": str(archived_word) if archived_word else "",
            "plano_archivado": str(archived_cad) if archived_cad else "",
        },
    }
    (job_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return archived_word, archived_cad


def build_source_label(source: dict) -> str:
    status = "activa" if source["activo"] else "pausada"
    return f"{source['nombre']} | {source['ruta']} | {status}"


from app.views.study_support import (
    add_user_once,
    apply_smb_credentials_for_ui,
    build_lan_share_targets,
    build_pc_user_summary,
    build_user_pc_map,
    compact_text,
    data_editor_records,
    discover_mikrotik_computers_for_ui,
    discover_mikrotik_networks_for_ui,
    extension_readability_label,
    get_activity_users_for_pc,
    get_pc_user_entries,
    is_process_running,
    load_mikrotik_computers_for_ui,
    load_mikrotik_networks_for_ui,
    load_mikrotik_shares_for_ui,
    load_stable_computers_for_ui,
    load_stable_inventory_into_session,
    only_real_pcs,
    pc_access_key,
    pc_compare_keys,
    render_network_scan_job_status,
    safe_metric_count,
    scan_sources,
    split_user_list,
    stable_computer_to_lan_row,
    stable_ui_key,
    start_network_scan_job,
    user_access_key,
    user_compare_key,
)


def reconcile_stale_background_jobs() -> int:
    if not _IA_DISPONIBLE:
        return 0
    if Path("/.dockerenv").exists() or os.getenv("LUNA_SKIP_PID_RECONCILE", "0") == "1":
        return 0
    if hasattr(_wa, "DB_PATH") and _wa is not analysis_service:
        updated_count = 0
        now_iso = datetime.now().isoformat()
        try:
            with sqlite3.connect(_wa.DB_PATH) as conn:
                rows = conn.execute(
                    "SELECT id, COALESCE(worker_pid, 0), COALESCE(estado_texto, '') "
                    "FROM sesiones WHERE estado='procesando'"
                ).fetchall()
                for job_id, worker_pid, estado_texto in rows:
                    if not worker_pid or is_process_running(worker_pid):
                        continue
                    conn.execute(
                        "UPDATE sesiones SET estado='error', fecha_fin=?, estado_texto=? WHERE id=?",
                        (now_iso, estado_texto or "Proceso worker detenido inesperadamente", job_id),
                    )
                    updated_count += 1
                conn.commit()
            return updated_count
        except Exception:
            return 0
    return analysis_service.reconcile_stale_background_jobs()


from app.views.components import (
    table_to_csv_bytes, render_csv_download, render_study_css, render_analysis_css,
    render_panel_title, render_study_stat_strip, render_study_path,
    render_analysis_shell_start, render_analysis_shell_end,
    render_data_stage, build_study_route_href, apply_study_route_query_params, 
    split_pc_access_key, split_user_access_key, share_route_name, 
    render_study_level_route, get_study_level_context, set_data_level, 
    get_data_level, clear_pc_master_filters, clear_share_root_filters, 
    user_detail_url, selected_user_activity_rows, normalize_user_file_rows
)
from app.views.users_ui import (
    render_user_file_access_list, render_selected_user_access,
    find_user_detail_row, render_user_detail_window,
    format_admin_timestamp, _get_available_models,
    _get_backend_status, _model_label
)
def render_session_topbar():
    _render_session_topbar_view(globals())


def init_session_state():
    _init_session_state_view(globals())


def render_login_screen():
    _render_login_screen_view(globals())


def render_project_selector():
    _render_project_selector_view(globals())

def save_uploaded_project_file(uploaded_file, project_id: int, kind: str):
    target_path = _project_file_target(project_id, uploaded_file, kind)
    target_path.write_bytes(uploaded_file.getbuffer())
    return target_path


def resolve_uploaded_project_files(archivo_word, archivo_cad):
    previous_word_path = _coerce_existing_path(st.session_state.get("uploaded_word_path"))
    previous_cad_path = _coerce_existing_path(st.session_state.get("uploaded_cad_path"))
    previous_word_name = st.session_state.get("uploaded_word_name") or (previous_word_path.name if previous_word_path else "")
    previous_cad_name = st.session_state.get("uploaded_cad_name") or (previous_cad_path.name if previous_cad_path else "")
    previous_word_signature = st.session_state.get("uploaded_word_signature") or (
        _path_file_signature(previous_word_path) if previous_word_path else ""
    )
    previous_cad_signature = st.session_state.get("uploaded_cad_signature") or (
        _path_file_signature(previous_cad_path) if previous_cad_path else ""
    )

    if st.session_state.proyecto_id and (
        not st.session_state.get("uploaded_word_path") or not st.session_state.get("uploaded_cad_path")
    ):
        hydrate_project_upload_state(st.session_state.proyecto_id)
        if previous_word_path and not _coerce_existing_path(st.session_state.get("uploaded_word_path")):
            st.session_state.uploaded_word_path = str(previous_word_path)
            st.session_state.uploaded_word_name = previous_word_name
            st.session_state.uploaded_word_signature = previous_word_signature
        if previous_cad_path and not _coerce_existing_path(st.session_state.get("uploaded_cad_path")):
            st.session_state.uploaded_cad_path = str(previous_cad_path)
            st.session_state.uploaded_cad_name = previous_cad_name
            st.session_state.uploaded_cad_signature = previous_cad_signature

    word_path = _coerce_existing_path(st.session_state.get("uploaded_word_path"))
    cad_path = _coerce_existing_path(st.session_state.get("uploaded_cad_path"))

    if archivo_word is not None:
        word_signature = _uploaded_file_signature(archivo_word)
        word_changed = word_signature != (st.session_state.get("uploaded_word_signature") or "")
        if word_changed or not word_path or not word_path.exists():
            word_path = save_uploaded_project_file(archivo_word, st.session_state.proyecto_id, "memoria")
            st.session_state.uploaded_word_path = str(word_path)
            st.session_state.uploaded_word_name = archivo_word.name
            st.session_state.uploaded_word_signature = word_signature
            _reset_individual_review("word")

    if archivo_cad is not None:
        cad_signature = _uploaded_file_signature(archivo_cad)
        cad_changed = cad_signature != (st.session_state.get("uploaded_cad_signature") or "")
        if cad_changed or not cad_path or not cad_path.exists():
            cad_path = save_uploaded_project_file(archivo_cad, st.session_state.proyecto_id, "plano")
            st.session_state.uploaded_cad_path = str(cad_path)
            st.session_state.uploaded_cad_name = archivo_cad.name
            st.session_state.uploaded_cad_signature = cad_signature
            _reset_individual_review("cad")

    if st.session_state.proyecto_id:
        update_project_files(st.session_state.proyecto_id, word_path, cad_path)

    return word_path, cad_path


def build_document_review(
    path: Path,
    source_label: str,
    *,
    project_name: str | None = None,
    model_name: str | None = None,
    rapid_mode: bool = False,
):
    if not path or not path.exists():
        return {"error": "Archivo no disponible", "path": str(path) if path else ""}
    if not backend_disponible():
        return {"error": "Motor LUNA no disponible", "path": str(path)}
    modelo_elegido = (model_name or "").strip() or None
    modo_rapido = bool(rapid_mode)
    if backend_api_disponible():
        backend_path = _backend_accessible_path(path)
        result = _backend_json(
            "POST",
            "/api/v1/reviews/document",
            payload={
                "path": backend_path,
                "source_label": source_label,
                "project_name": project_name or path.stem,
                "model_name": modelo_elegido,
                "rapid_mode": modo_rapido,
            },
            timeout=420,
        )
        if result.get("marked_docx_base64"):
            result["marked_docx_bytes"] = base64.b64decode(result.pop("marked_docx_base64"))
        return result
    return analysis_service.review_document(
        path,
        source_label,
        project_name=project_name or path.stem,
        model_name=modelo_elegido,
        rapid_mode=modo_rapido,
    )


def _run_document_review_task(
    request_id: str,
    path: Path,
    source_label: str,
    *,
    project_name: str | None = None,
    model_name: str | None = None,
    rapid_mode: bool = False,
) -> dict:
    result = build_document_review(
        path,
        source_label,
        project_name=project_name,
        model_name=model_name,
        rapid_mode=rapid_mode,
    )
    result["request_id"] = request_id
    result["path"] = str(path)
    return result


def _start_document_review_task(kind: str, path: Path, source_label: str) -> None:
    if not path or not path.exists():
        if kind == "word":
            st.session_state.word_review = {"error": "Archivo no disponible", "path": str(path) if path else ""}
        else:
            st.session_state.cad_review = {"error": "Archivo no disponible", "path": str(path) if path else ""}
        return

    request_id = uuid.uuid4().hex
    future = REVIEW_EXECUTOR.submit(
        _run_document_review_task,
        request_id,
        path,
        source_label,
        project_name=st.session_state.get("proyecto_nombre") or path.stem,
        model_name=(st.session_state.get("topbar_model") or "").strip() or None,
        rapid_mode=bool(st.session_state.get("modo_rapido", False)),
    )
    REVIEW_FUTURES[request_id] = future
    if kind == "word":
        st.session_state.word_review = {"status": "running", "path": str(path), "request_id": request_id}
        st.session_state.word_review_future = future
        st.session_state.word_review_running = True
        st.session_state.word_review_started_at = datetime.now().isoformat(timespec="seconds")
        st.session_state.word_review_request_id = request_id
        st.session_state.word_review_target_path = str(path)
    else:
        st.session_state.cad_review = {"status": "running", "path": str(path), "request_id": request_id}
        st.session_state.cad_review_future = future
        st.session_state.cad_review_running = True
        st.session_state.cad_review_started_at = datetime.now().isoformat(timespec="seconds")
        st.session_state.cad_review_request_id = request_id
        st.session_state.cad_review_target_path = str(path)


def _poll_document_review_tasks() -> None:
    for kind in ("word", "cad"):
        future_key = f"{kind}_review_future"
        running_key = f"{kind}_review_running"
        result_key = f"{kind}_review"
        request_key = f"{kind}_review_request_id"
        target_key = f"{kind}_review_target_path"
        future = st.session_state.get(future_key)
        request_id = st.session_state.get(request_key) or ""
        if future is None and request_id:
            future = REVIEW_FUTURES.get(request_id)
            if future is not None:
                st.session_state[future_key] = future
        if future is None:
            st.session_state[running_key] = False
            continue
        if not future.done():
            st.session_state[running_key] = True
            continue
        try:
            result = future.result()
            current_request_id = request_id
            if current_request_id and result.get("request_id") and result.get("request_id") != current_request_id:
                st.session_state[future_key] = None
                st.session_state[running_key] = False
                st.session_state[f"{kind}_review_started_at"] = None
                continue
            target_path = st.session_state.get(target_key) or ""
            if target_path and result.get("path") and result.get("path") != target_path:
                st.session_state[future_key] = None
                st.session_state[running_key] = False
                st.session_state[f"{kind}_review_started_at"] = None
                continue
            st.session_state[running_key] = False
            st.session_state[result_key] = _ensure_review_download(
                kind,
                result,
                st.session_state.get("proyecto_nombre"),
            )
            _sync_active_block_state()
        except Exception as exc:
            st.session_state[result_key] = {"error": str(exc)}
        st.session_state[future_key] = None
        st.session_state[running_key] = False
        st.session_state[f"{kind}_review_started_at"] = None
        if request_id:
            REVIEW_FUTURES.pop(request_id, None)


def _format_review_elapsed(started_at: str | None) -> str:
    if not started_at:
        return "0s"
    try:
        start_dt = datetime.fromisoformat(started_at)
        elapsed = max(0, int((datetime.now() - start_dt).total_seconds()))
    except Exception:
        return "0s"
    minutes, seconds = divmod(elapsed, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}h {minutes}m {seconds}s"
    if minutes:
        return f"{minutes}m {seconds}s"
    return f"{seconds}s"


def _estimate_review_progress(started_at: str | None) -> int:
    if not started_at:
        return 0
    try:
        elapsed = max(0, int((datetime.now() - datetime.fromisoformat(started_at)).total_seconds()))
    except Exception:
        return 0
    if elapsed <= 5:
        return 10
    if elapsed <= 15:
        return 25
    if elapsed <= 30:
        return 45
    if elapsed <= 60:
        return 65
    if elapsed <= 120:
        return 82
    return 92


from app.views.analysis_ui import (
    render_document_review_progress as _render_document_review_progress_view,
    _render_review_download_card,
    send_files_to_backend,
    render_analysis_progress,
    render_observations,
)
from app.views.study_page import render_estudio_tab as _render_estudio_tab_view
from app.views.redlocal_ui import (
    render_managed_computers_admin, render_pc_master_overview,
    render_focused_pc_users_panel, render_mikrotik_computadoras_panel,
    render_shared_root_documents, render_compact_share_metrics,
    render_mikrotik_compartidos_panel, render_redlocal_home
)


def render_project_blocks_home() -> None:
    _render_project_blocks_home_view(globals())


def render_block_analysis_workspace() -> None:
    _render_block_analysis_workspace_view(globals())


def render_document_review_progress(kind: str, label: str, *, has_file: bool, current_review: dict | None = None) -> None:
    _render_document_review_progress_view(
        globals(),
        kind,
        label,
        has_file=has_file,
        current_review=current_review,
    )


def render_estudio_tab():
    _render_estudio_tab_view(globals())


def render_project_screen():
    render_session_topbar()
    if _active_block_id():
        render_block_analysis_workspace()
    else:
        render_project_blocks_home()


def render_user_admin_panel():
    _render_user_admin_panel_view(globals())


def main():
    init_session_state()

    try:
        init_db()
    except psycopg.Error as exc:
        st.title("LUNA")
        st.error("No se pudo conectar a PostgreSQL.")
        st.code(str(exc))
        st.info(
            "Revisa las variables del archivo .env o confirma que PostgreSQL este disponible "
            "antes de continuar."
        )
        return

    reconcile_stale_background_jobs()

    if not st.session_state.logged_in:
        # Intentar recuperar sesion desde token en la URL (?t=...)
        token_url = st.query_params.get("t", "")
        if token_url:
            usuario_recuperado = _verificar_token_sesion(token_url)
            if usuario_recuperado and _sync_logged_user(usuario_recuperado):
                st.session_state.session_token = token_url
            st.rerun()

    if st.session_state.logged_in:
        if not _sync_logged_user(st.session_state.get("usuario")):
            st.session_state.logged_in = False
            st.session_state.usuario = None
            st.session_state.usuario_id = None
            st.session_state.access_level = "projects"
            st.session_state.session_token = ""
            st.query_params.clear()
            st.rerun()

        if not _user_can_access_projects() and st.session_state.get("proyecto_id") is not None:
            st.session_state.proyecto_id = None
            st.session_state.proyecto_nombre = None

        selected_project_id = st.session_state.get("proyecto_id")
        if selected_project_id and not user_can_access_project(
            int(selected_project_id),
            owner_user_id=_current_user_id(),
            include_all=_current_access_level() == "admin",
        ):
            st.session_state.proyecto_id = None
            st.session_state.proyecto_nombre = None
            st.rerun()

    if not st.session_state.logged_in:
        render_login_screen()
    elif st.query_params.get("admin_panel", "") == "usuarios":
        render_user_admin_panel()
    elif st.query_params.get("view", "") == "user_detail":
        render_user_detail_window()
    elif st.session_state.proyecto_id is None:
        render_project_selector()
    else:
        render_project_screen()


if __name__ == "__main__":
    main()
