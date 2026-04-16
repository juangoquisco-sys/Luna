import streamlit as st
import os
import re
import pandas as pd
import json
import base64
import mimetypes
import streamlit.components.v1 as components
from typing import Any
from pathlib import Path, PureWindowsPath
from datetime import datetime
import time
from urllib.parse import quote, urlsplit, urlunsplit
from html import escape

from luna.compare_context import observation_origin_key, summarize_compare_observation_origins
from luna.text_normalization import repair_text

from app.views.components import *

from app.core.api_client import (
    BACKEND_CONTAINER_ROOT,
    backend_api_disponible,
    backend_disponible,
    _backend_json,
    _backend_accessible_path,
)
from app.core.jobs_client import (
    cancel_analysis_job,
    load_job_artifacts,
    load_job_events,
    load_job_feedback,
    load_job_stage_baselines,
    retry_analysis_job,
    load_job_evidences,
    load_job_llm_runs,
    load_pipeline_queue_health,
    load_job_report_bytes,
    load_job_stages,
    submit_job_feedback,
)
from luna import analysis_service
from app.views_project import (
    render_block_analysis_workspace as _render_block_analysis_workspace_view,
    render_project_blocks_home as _render_project_blocks_home_view,
)


_TOP_LEVEL_STAGE_GROUPS = (
    ("memory", "1. Revision de memoria de calculo", {"memory_extract", "memory_review"}),
    ("plan", "2. Revision de planos", {"plan_extract", "plan_review"}),
    ("compare", "3. Compatibilizacion", {"compare_review", "quality_gate", "final_report"}),
)

_STAGE_STATUS_LABELS = {
    "pending": "Pendiente",
    "queued": "En cola",
    "running": "Trabajando",
    "completed": "Terminado",
    "failed": "Error",
}

_STAGE_DISPLAY_LABELS = {
    "memory_extract": "Memoria",
    "memory_review": "Revision de memoria",
    "plan_extract": "Planos",
    "plan_review": "Revision de planos",
    "compare_review": "Compatibilizacion",
    "quality_gate": "Control de calidad",
    "final_report": "Reporte final",
}

_ARTIFACT_TYPE_LABELS = {
    "memory_extract_json": "Extraccion memoria JSON",
    "memory_review_json": "Revision memoria JSON",
    "memory_review_docx": "Word revisado",
    "plan_extract_json": "Extraccion planos JSON",
    "plan_review_json": "Revision planos JSON",
    "plan_review_docx": "Plano revisado",
    "compare_review_json": "Comparativo JSON",
    "quality_gate_json": "Calidad JSON",
    "final_report_json": "Reporte JSON",
    "final_report_md": "Reporte Markdown",
    "final_report_docx": "Reporte Word",
    "report_docx": "Informe Word final",
    "observations_json": "Observaciones JSON",
}

_SYSTEM_MODEL_NAMES = {
    "doc-parser",
    "cad-parser",
    "pdf-parser",
    "text-parser",
}


def _ui_text(value: object, fallback: str = "") -> str:
    text = repair_text(value).strip()
    return text or fallback


def _ui_multiline_text(value: object, fallback: str = "") -> str:
    text = repair_text(value).strip()
    return text or fallback


def _guess_model_provider(model_name: str) -> str:
    raw = str(model_name or "").strip().lower()
    if not raw:
        return ""
    if raw.startswith("llm2::") or "deepseek" in raw:
        return "deepseek"
    if raw.startswith("gpt-") or "openai" in raw:
        return "openai"
    return ""


def _format_model_display(model_name: object, provider: object = "") -> str:
    raw_name = str(model_name or "").strip()
    raw_provider = str(provider or "").strip()
    normalized_name = raw_name.lower()
    normalized_provider = raw_provider.lower()

    if normalized_name.startswith("llm2::"):
        raw_name = raw_name.split("::", 1)[1].strip()
        normalized_name = raw_name.lower()
        if not raw_provider:
            raw_provider = _guess_model_provider(raw_name)
            normalized_provider = raw_provider.lower()

    if (
        normalized_provider == "system"
        or normalized_name in _SYSTEM_MODEL_NAMES
        or normalized_name.endswith("-parser")
    ):
        return ""

    if not raw_provider:
        raw_provider = _guess_model_provider(raw_name)

    if raw_name and raw_provider:
        return f"{raw_name} ({raw_provider})"
    return raw_name or raw_provider


def _selected_analysis_model_label(stage_rows: list[dict], llm_runs: list[dict]) -> str:
    session_model = _format_model_display(st.session_state.get("topbar_model") or "")
    if session_model:
        return session_model

    for item in llm_runs:
        display = _format_model_display(item.get("model_name"), item.get("provider"))
        if display:
            return display

    for row in stage_rows:
        display = _format_model_display(row.get("model_name"), row.get("model_provider"))
        if display:
            return display

    return "-"


def _download_mime_for_path(path: Path) -> str:
    suffix = path.suffix.lower()
    explicit_mimes = {
        ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ".doc": "application/msword",
        ".pdf": "application/pdf",
        ".dxf": "application/dxf",
        ".dwg": "application/acad",
        ".json": "application/json",
        ".txt": "text/plain; charset=utf-8",
    }
    if suffix in explicit_mimes:
        return explicit_mimes[suffix]
    guessed, _ = __import__("mimetypes").guess_type(path.name)
    return guessed or "application/octet-stream"


def _render_disabled_action_button(container, label: str, key: str) -> None:
    button_id = "".join(char if char.isalnum() else "-" for char in key)
    with container:
        components.html(
            f"""
            <div style="width:100%;padding:0;margin:0;">
              <button id="{button_id}" type="button" aria-disabled="true" style="
                width:100%;
                min-height:2.38rem;
                padding:0.48rem 0.85rem;
                border:1px solid rgba(148,163,184,0.28);
                border-radius:8px;
                color:#f8fafc;
                background:rgba(15,23,42,0.22);
                font-family:Arial, 'Segoe UI', sans-serif;
                font-size:0.88rem;
                font-weight:650;
                line-height:1.15;
                white-space:nowrap;
                overflow:hidden;
                text-overflow:ellipsis;
                opacity:0.62;
                cursor:default;
                pointer-events:none;
              ">{escape(label)}</button>
            </div>
            """,
            height=72,
        )


def _render_file_action(container, label: str, path: Path | None, key: str) -> None:
    if not path or not path.exists():
        _render_disabled_action_button(container, label, key=f"{key}_disabled")
        return
    container.download_button(
        label,
        data=path.read_bytes(),
        file_name=path.name,
        mime=_download_mime_for_path(path),
        key=key,
        use_container_width=True,
    )


def _browser_backend_base_url() -> str:
    context_url = str(getattr(st.context, "url", "") or "").strip()
    if context_url:
        parsed = urlsplit(context_url)
        hostname = parsed.hostname or "127.0.0.1"
        return urlunsplit((parsed.scheme or "http", f"{hostname}:8602", "", "", ""))
    from app.core.api_client import LUNA_API_URL

    return LUNA_API_URL


def _build_open_file_url(path: Path | None) -> str:
    if not path or not path.exists():
        return ""
    return f"{_browser_backend_base_url()}/api/v1/open-file?path={quote(str(path))}"


def _build_client_file_path(path: Path | None) -> str:
    if not path or not path.exists():
        return ""

    host_root = str(os.getenv("LUNA_HOST_PROJECT_ROOT", "") or "").strip()
    if not host_root:
        return ""

    try:
        resolved = path.resolve()
    except Exception:
        resolved = path

    try:
        relative = resolved.relative_to(BACKEND_CONTAINER_ROOT)
    except ValueError:
        return str(resolved)

    return str(PureWindowsPath(host_root).joinpath(*relative.parts))


def _file_uri_from_path_text(path_text: str) -> str:
    normalized = str(path_text or "").strip()
    if not normalized:
        return ""
    if re.match(r"^[A-Za-z]:[\\/]", normalized):
        windows_path = normalized.replace("\\", "/")
        return f"file:///{quote(windows_path, safe=':/-_.() ')}".replace(" ", "%20")
    return Path(normalized).resolve().as_uri()


def _build_client_file_uri(path: Path | None) -> str:
    host_path = _build_client_file_path(path)
    return _file_uri_from_path_text(host_path) if host_path else ""


def _local_opener_url() -> str:
    configured_url = str(os.getenv("LUNA_LOCAL_OPENER_URL", "http://127.0.0.1:8711") or "").strip().rstrip("/")
    if not configured_url:
        return ""

    parsed_configured = urlsplit(configured_url)
    configured_host = (parsed_configured.hostname or "").strip().lower()
    if configured_host not in {"127.0.0.1", "localhost", "::1"}:
        return configured_url

    context_url = str(getattr(st.context, "url", "") or "").strip()
    if not context_url:
        return configured_url

    parsed_context = urlsplit(context_url)
    browser_host = (parsed_context.hostname or "").strip()
    if not browser_host or browser_host.lower() in {"127.0.0.1", "localhost", "::1"}:
        return configured_url

    opener_netloc = browser_host
    if parsed_configured.port:
        opener_netloc = f"{browser_host}:{parsed_configured.port}"

    return urlunsplit(
        (
            parsed_context.scheme or parsed_configured.scheme or "http",
            opener_netloc,
            parsed_configured.path,
            parsed_configured.query,
            parsed_configured.fragment,
        )
    ).rstrip("/")


def _render_local_open_action(container, label: str, path: Path | None, key: str, app_kind: str) -> bool:
    local_path = _build_client_file_path(path)
    opener_url = _local_opener_url()
    if not local_path or not opener_url:
        return False

    button_id = "".join(char if char.isalnum() else "-" for char in key)
    label_json = json.dumps(label, ensure_ascii=False)
    path_json = json.dumps(local_path, ensure_ascii=False)
    app_json = json.dumps(app_kind, ensure_ascii=False)
    opener_json = json.dumps(f"{opener_url}/open", ensure_ascii=False)

    with container:
        components.html(
            f"""
            <div style="width:100%;padding:0;margin:0;">
              <button id="{button_id}" type="button" style="
                width:100%;
                min-height:2.38rem;
                padding:0.48rem 0.85rem;
                border:1px solid rgba(148,163,184,0.28);
                border-radius:8px;
                color:#f8fafc;
                background:rgba(15,23,42,0.22);
                font-family:Arial, 'Segoe UI', sans-serif;
                font-size:0.88rem;
                font-weight:650;
                line-height:1.15;
                cursor:pointer;
                white-space:nowrap;
                overflow:hidden;
                text-overflow:ellipsis;
              ">{escape(label)}</button>
              <div id="{button_id}-status" style="
                display:none;
                margin-top:0.35rem;
                color:#fca5a5;
                font-size:0.84rem;
                line-height:1.2;
              "></div>
            </div>
            <script>
              const btn = document.getElementById({json.dumps(button_id)});
              const status = document.getElementById({json.dumps(button_id + "-status")});
              btn.addEventListener("click", async () => {{
                btn.disabled = true;
                const original = btn.textContent;
                btn.textContent = "Abriendo...";
                status.style.display = "none";
                status.textContent = "";
                try {{
                  const response = await fetch({opener_json}, {{
                    method: "POST",
                    headers: {{ "Content-Type": "application/json" }},
                    body: JSON.stringify({{ path: {path_json}, app: {app_json} }})
                  }});
                  if (!response.ok) {{
                    const payload = await response.json().catch(() => ({{ detail: "No se pudo abrir el archivo." }}));
                    throw new Error(payload.detail || "No se pudo abrir el archivo.");
                  }}
                  btn.textContent = "Abierto";
                  setTimeout(() => {{
                    btn.textContent = original;
                    btn.disabled = false;
                  }}, 1200);
                }} catch (error) {{
                  const fallbackMessage = (
                    error instanceof TypeError
                      ? "No se pudo conectar con el servicio de apertura local. Reinicia LUNA o verifica el puerto 8711."
                      : "No se pudo abrir el archivo."
                  );
                  status.textContent = error.message || fallbackMessage;
                  status.style.display = "block";
                  btn.textContent = original;
                  btn.disabled = false;
                }}
              }});
            </script>
            """,
            height=72,
        )
    return True


def _render_protocol_link_action(container, label: str, url: str, key: str) -> None:
    if not url:
        _render_disabled_action_button(container, label, key=f"{key}_disabled")
        return
    class_name = "".join(char if char.isalnum() else "-" for char in key)
    container.markdown(
        f"""
        <style>
            .{class_name} {{
                display: flex;
                width: 100%;
                min-height: 2.38rem;
                padding: 0.48rem 0.85rem;
                border: 1px solid rgba(148, 163, 184, 0.28);
                border-radius: 8px;
                color: #f8fafc !important;
                text-decoration: none !important;
                align-items: center;
                justify-content: center;
                text-align: center;
                font-weight: 650;
                font-family: Arial, 'Segoe UI', sans-serif;
                font-size: 0.88rem;
                line-height: 1.15;
                background: rgba(15, 23, 42, 0.22);
                box-sizing: border-box;
                white-space: nowrap;
                overflow: hidden;
                text-overflow: ellipsis;
            }}
            .{class_name}:hover {{
                border-color: rgba(96, 165, 250, 0.6);
                background: rgba(30, 41, 59, 0.4);
            }}
        </style>
        <a class="{class_name}" href="{escape(url, quote=True)}" target="_self">{escape(label)}</a>
        """,
        unsafe_allow_html=True,
    )


def _render_static_action_button(container, label: str, key: str) -> None:
    button_id = "".join(char if char.isalnum() else "-" for char in key)
    with container:
        components.html(
            f"""
            <div style="width:100%;padding:0;margin:0;">
              <button id="{button_id}" type="button" aria-disabled="true" style="
                width:100%;
                min-height:2.38rem;
                padding:0.48rem 0.85rem;
                border:1px solid rgba(148,163,184,0.28);
                border-radius:8px;
                color:#f8fafc;
                background:rgba(15,23,42,0.22);
                font-family:Arial, 'Segoe UI', sans-serif;
                font-size:0.88rem;
                font-weight:650;
                line-height:1.15;
                white-space:nowrap;
                overflow:hidden;
                text-overflow:ellipsis;
                opacity:1;
                cursor:default;
                pointer-events:none;
              ">{escape(label)}</button>
            </div>
            """,
            height=72,
        )


def _render_open_file_action(container, label: str, path: Path | None, key: str) -> None:
    if not path or not path.exists():
        _render_disabled_action_button(container, label, key=f"{key}_disabled")
        return
    if _render_local_open_action(container, label, path, key=key, app_kind="default"):
        return
    local_uri = _build_client_file_uri(path)
    if local_uri:
        _render_protocol_link_action(container, label, local_uri, key=key)
        return
    target_url = _build_open_file_url(path)
    container.link_button(
        label,
        url=target_url,
        use_container_width=True,
    )


def _render_open_word_action(container, label: str, path: Path | None, key: str) -> None:
    if not path or not path.exists():
        _render_disabled_action_button(container, label, key=f"{key}_disabled")
        return
    if _render_local_open_action(container, label, path, key=key, app_kind="word"):
        return
    target_url = _build_client_file_uri(path) or _build_open_file_url(path)
    if not target_url:
        _render_disabled_action_button(container, label, key=f"{key}_disabled")
        return
    _render_protocol_link_action(
        container,
        label,
        f"ms-word:ofe|u|{target_url}",
        key=key,
    )


def render_document_review_progress(ctx: dict[str, Any], kind: str, label: str, *, has_file: bool, current_review: dict | None = None) -> None:
    current_review = current_review or {}
    ctx["_poll_document_review_tasks"]()
    running = bool(st.session_state.get(f"{kind}_review_running"))
    started_at = st.session_state.get(f"{kind}_review_started_at")

    if running:
        progress_val = ctx["_estimate_review_progress"](started_at)
        st.progress(progress_val / 100)
        st.caption(
            f"{label}: {progress_val}% | trabajando en segundo plano | tiempo {ctx['_format_review_elapsed'](started_at)}"
        )
        return

    if current_review.get("error"):
        st.progress(0.0)
        st.caption(f"{label}: 0% | hubo un error en la revision")
        return

    if current_review.get("download_path") or current_review.get("reviewed_at") or current_review.get("observations"):
        st.progress(1.0)
        st.caption(f"{label}: 100% | revision terminada")
        return

    if has_file:
        st.progress(0.0)
        st.caption(f"{label}: 0% | archivo cargado, listo para procesar")


def format_review_observation_markdown(observation: dict, source_label: str) -> str:
    title = _ui_text(observation.get("titulo_ia") or observation.get("titulo"), "Observacion tecnica")
    element = _ui_text(observation.get("elemento"), "No identificado")
    location = _ui_text(observation.get("ubicacion"), "Sin ubicacion")
    status = _ui_text(observation.get("estado") or observation.get("estado_obs"), "OBSERVACION").upper()
    memory_text = _ui_text(observation.get("memoria_calculo"))
    plan_text = _ui_text(observation.get("plano_cad"))
    analysis = _ui_multiline_text(
        observation.get("resumen_ia") or observation.get("descripcion"),
        "Sin analisis tecnico.",
    )
    recommendation = _ui_multiline_text(
        observation.get("recomendacion_ia") or observation.get("recomendacion"),
        "Verificar y corregir el documento.",
    )
    source_is_memory = source_label.upper().startswith("MEMORIA")

    if source_is_memory and not memory_text:
        memory_text = "Evidencia detectada dentro de la memoria revisada."
    if source_label.upper().startswith("PLANO") and not plan_text:
        plan_text = "Evidencia detectada dentro del plano revisado."

    has_word_evidence = bool(memory_text)
    if status == "CONFORME" and has_word_evidence:
        compatibility_ok = "SI"
        engineering_ok = "SI"
        verification_reason = "Los cuadros de texto/calculo mantienen consistencia interna para este elemento estructural."
    elif status == "NO CONFORME":
        compatibility_ok = "NO"
        engineering_ok = "NO"
        verification_reason = "Se detecta incompatibilidad interna de datos para el elemento estructural analizado."
    else:
        compatibility_ok = "NO"
        engineering_ok = "NO"
        verification_reason = "Hay observaciones abiertas; requiere validacion tecnica antes de dar conformidad."

    if not has_word_evidence:
        verification_reason = (
            "No hay evidencia textual suficiente en el Word para cerrar la compatibilidad interna; "
            "se requiere completar trazabilidad del dato."
        )

    evidence_block = (
        f"**Evidencia en memoria / texto:** {memory_text or 'Sin dato explicito en la memoria revisada.'}\n\n"
    )
    if not source_is_memory:
        evidence_block += (
            f"**Evidencia en plano / fuente grafica:** {plan_text or 'Sin dato explicito en el plano o fuente complementaria.'}\n\n"
        )

    return (
        f"**Incompatibilidad detectada:** {title}\n\n"
        f"**Elemento estructural observado:** {element}\n\n"
        f"**Ubicacion / tramo / referencia:** {location}\n\n"
        f"{evidence_block}"
        f"**Estado profesional:** {status}\n\n"
        f"**Analisis tecnico profesional:** {analysis}\n\n"
        f"**Correccion requerida:** {recommendation}\n\n"
        "**Verificacion tecnica de calculo:**\n"
        f"- Compatibilidad interna de datos (cuadros de texto/calculo): {compatibility_ok}.\n"
        f"- Datos del elemento estructural correctos: {engineering_ok}.\n"
        f"- Sustento tecnico: {verification_reason}\n\n"
        "**Captura/Referencia visual:**\n"
        "[Pegar aqui el recorte puntual donde aparece el error en el Word]"
    )


def _render_review_download_card(
    ctx: dict[str, Any],
    title: str,
    current_review: dict,
    *,
    block: dict,
    kind: str,
    key_prefix: str,
    running: bool = False,
) -> dict | None:
    with st.container(border=True):
        st.markdown(f"**{title}**")
        if running:
            st.info("La revision esta trabajando. El archivo aparecera aqui cuando termine.")
            return None
        if current_review.get("error"):
            st.error(current_review["error"])
            return None

        history = ctx["_block_review_history"](block, kind)
        if not history:
            st.caption("Todavia no hay revisiones guardadas para esta etapa.")
            return None

        option_map = {str(item.get("run_id") or "").strip(): item for item in history if item.get("run_id")}
        option_ids = [item for item in option_map if item]
        if not option_ids:
            st.caption("Todavia no hay revisiones guardadas para esta etapa.")
            return None

        selected_run = ctx["_resolve_selected_review_run"](block, kind)
        selected_run_id = str((selected_run or {}).get("run_id") or option_ids[0]).strip()
        widget_key = f"selected_review_history_{kind}_{ctx['_active_block_id']()}"
        if widget_key not in st.session_state or st.session_state.get(widget_key) not in option_map:
            st.session_state[widget_key] = selected_run_id

        st.markdown("**Historial de revisiones**")

        total_reviews = len(option_ids)
        order_map = {run_id: total_reviews - index for index, run_id in enumerate(option_ids)}

        def _history_observations_count(item: dict[str, Any]) -> int:
            observations = item.get("observations")
            if isinstance(observations, list):
                return len(observations)
            raw_count = item.get("observations_count")
            if raw_count not in (None, ""):
                try:
                    return int(raw_count)
                except Exception:
                    pass
            review_json_path = str(item.get("review_json_path") or "").strip()
            if review_json_path:
                try:
                    payload = json.loads(Path(review_json_path).read_text(encoding="utf-8", errors="replace"))
                    payload_observations = payload.get("observations")
                    if isinstance(payload_observations, list):
                        return len(payload_observations)
                except Exception:
                    pass
            return 0

        def _history_model_label(item: dict[str, Any]) -> str:
            model_name = str(item.get("model_name") or "").strip()
            provider = str(item.get("provider") or "").strip()
            review_json_path = str(item.get("review_json_path") or "").strip()

            if (not model_name or not provider) and review_json_path:
                try:
                    payload = json.loads(Path(review_json_path).read_text(encoding="utf-8", errors="replace"))
                    if not model_name:
                        model_name = str(
                            payload.get("resolved_model_name")
                            or payload.get("model_name")
                            or payload.get("model")
                            or ""
                        ).strip()
                    if not provider:
                        provider = str(payload.get("provider") or "").strip()
                except Exception:
                    pass

            if model_name and provider:
                return f"{model_name} ({provider})"
            return model_name or provider or "-"

        def _format_option(run_id: str) -> str:
            item = option_map[run_id]
            reviewed_at = str(ctx["_history_entry_effective_reviewed_at"](item) or "").replace("T", " ")[:16] or "sin fecha"
            observations = _history_observations_count(item)
            return f"Revision {order_map[run_id]} | {reviewed_at} | {observations} obs"

        selected_option = st.selectbox(
            "Seleccionar revision",
            option_ids,
            key=widget_key,
            format_func=_format_option,
            label_visibility="collapsed",
        )

        selected_entry = option_map.get(selected_option) or selected_run or history[0]
        current_selected_entry = option_map.get(selected_run_id) or selected_run or history[0]
        selected_model_label = _history_model_label(selected_entry)
        current_selected_model_label = _history_model_label(current_selected_entry)
        review_scope_label = "memoria" if kind == "word" else "plano"
        if selected_option == selected_run_id:
            st.caption(
                f"Revision activa de {review_scope_label}: "
                f"{_format_option(selected_option)} | Modelo IA usado en este analisis: {selected_model_label}"
            )
        else:
            st.caption(
                f"Vista previa de {review_scope_label}: {_format_option(selected_option)} | Modelo IA usado en esta revision: {selected_model_label}"
            )
            st.caption(
                f"Revision activa de {review_scope_label}: "
                f"{_format_option(str(current_selected_entry.get('run_id') or selected_run_id))} | "
                f"Modelo IA usado en este analisis: {current_selected_model_label}"
            )

        native_source_path = str(selected_entry.get("source_archive_path") or selected_entry.get("source_path") or "").strip()
        active_download_path = str(selected_entry.get("download_path") or "").strip()
        report_download_path = str(selected_entry.get("report_download_path") or "").strip()
        native_file = Path(native_source_path) if native_source_path and Path(native_source_path).exists() else None
        reviewed_file = Path(active_download_path) if active_download_path and Path(active_download_path).exists() else None
        report_file = Path(report_download_path) if report_download_path and Path(report_download_path).exists() else None

        source_label = str(selected_entry.get("source_name") or "").strip()
        if native_file:
            st.caption(f"Archivo nativo: {source_label or native_file.name}")

        secondary_file = report_file or reviewed_file
        reviewed_cad_file = reviewed_file if reviewed_file and reviewed_file.suffix.lower() in {".dwg", ".dxf"} else native_file
        secondary_label = (
            "Abrir informe de observaciones"
            if report_file is not None
            else ("Abrir Word revisado" if kind == "word" else "Abrir plano revisado")
        )
        if kind == "cad":
            action_cols = st.columns(4)
            _render_open_file_action(
                action_cols[0],
                "Ver DWG nativo",
                native_file,
                key=f"{key_prefix}_open_cad_native_dwg",
            )
            _render_open_word_action(
                action_cols[1],
                "Ver Word revisado",
                reviewed_file,
                key=f"{key_prefix}_open_cad_reviewed_word",
            )
            _render_open_file_action(
                action_cols[2],
                "Ver DWG revisado",
                reviewed_cad_file,
                key=f"{key_prefix}_open_cad_reviewed_dwg",
            )
        else:
            action_cols = st.columns([1.0, 1.0, 1.2])
            if kind == "word":
                _render_file_action(
                    action_cols[0],
                    "Descargar Word nativo",
                    native_file,
                    key=f"{key_prefix}_download_native_word",
                )
            else:
                _render_file_action(
                    action_cols[0],
                    "Descargar plano nativo",
                    native_file,
                    key=f"{key_prefix}_download_native_file",
                )
            if report_file is not None:
                _render_file_action(
                    action_cols[1],
                    "Descargar informe de observaciones",
                    report_file,
                    key=f"{key_prefix}_download_report_file",
                )
            else:
                if kind == "word":
                    _render_file_action(
                        action_cols[1],
                        "Descargar Word revisado",
                        secondary_file,
                        key=f"{key_prefix}_download_secondary_word",
                    )
                else:
                    _render_file_action(
                        action_cols[1],
                        secondary_label.replace("Abrir", "Descargar", 1),
                        secondary_file,
                        key=f"{key_prefix}_download_secondary_file",
                    )

            if kind == "word":
                open_cols = st.columns([1.0, 1.0, 1.2])
                _render_open_word_action(
                    open_cols[0],
                    "Abrir Word nativo",
                    native_file,
                    key=f"{key_prefix}_open_native_word",
                )
                if report_file is not None:
                    _render_open_word_action(
                        open_cols[1],
                        "Abrir informe de observaciones",
                        report_file,
                        key=f"{key_prefix}_open_report_file",
                    )
                else:
                    _render_open_word_action(
                        open_cols[1],
                        "Abrir Word revisado",
                        secondary_file,
                        key=f"{key_prefix}_open_secondary_word",
                    )

        select_button_label = "Revision activa" if selected_option == selected_run_id else "Usar esta revision"
        select_container = action_cols[3] if kind == "cad" else (open_cols[2] if kind == "word" else action_cols[2])
        if selected_option == selected_run_id:
            _render_static_action_button(
                select_container,
                select_button_label,
                key=f"{key_prefix}_selected_for_compare_static",
            )
        else:
            if select_container.button(
                select_button_label,
                use_container_width=True,
                key=f"{key_prefix}_select_for_compare",
                type="secondary",
            ):
                updated_block = ctx["update_project_block"](
                    ctx["DATA_DIR"],
                    st.session_state.get("proyecto_nombre") or "",
                    ctx["_active_block_id"](),
                    {"selected_review_runs": {kind: selected_option}},
                )
                if updated_block is not None:
                    ctx["_set_active_block"](updated_block)
                st.rerun()

        return selected_entry


def send_files_to_backend(
    project_name: str,
    word_path: Path | None,
    cad_path: Path | None,
    *,
    selected_review_json_paths: dict[str, Path | None] | None = None,
    selected_review_run_ids: dict[str, str] | None = None,
):
    """Lanza el analisis IA contra el backend HTTP o, en fallback, el servicio local."""
    if not backend_disponible():
        return {"error": "Motor IA no disponible"}
    modelo_elegido = (st.session_state.get("topbar_model") or "").strip()
    modo_rapido = st.session_state.get("modo_rapido", False)
    selected_review_json_paths = selected_review_json_paths or {}
    selected_review_run_ids = selected_review_run_ids or {}
    if backend_api_disponible():
        return _backend_json(
            "POST",
            "/api/v1/jobs",
            payload={
                "project_name": project_name,
                "word_path": _backend_accessible_path(word_path),
                "cad_path": _backend_accessible_path(cad_path),
                "project_id": st.session_state.get("proyecto_id"),
                "block_name": st.session_state.get("active_analysis_block_name") or "",
                "requested_by": st.session_state.get("usuario") or "",
                "model_name": modelo_elegido,
                "rapid_mode": bool(modo_rapido),
                "selected_word_review_json_path": _backend_accessible_path(selected_review_json_paths.get("word")),
                "selected_cad_review_json_path": _backend_accessible_path(selected_review_json_paths.get("cad")),
                "selected_word_run_id": str(selected_review_run_ids.get("word") or ""),
                "selected_cad_run_id": str(selected_review_run_ids.get("cad") or ""),
            },
            timeout=20,
        )
    return analysis_service.start_analysis_job(
        project_name,
        word_path,
        cad_path,
        project_id=st.session_state.get("proyecto_id"),
        block_name=st.session_state.get("active_analysis_block_name") or "",
        requested_by=st.session_state.get("usuario") or "",
        model_name=modelo_elegido,
        rapid_mode=bool(modo_rapido),
        selected_review_json_paths=selected_review_json_paths,
        selected_review_run_ids=selected_review_run_ids,
    )


def _stage_status_label(status: str) -> str:
    return _STAGE_STATUS_LABELS.get(str(status or "").strip().lower(), str(status or "Pendiente"))


def _stage_display_label(stage_name: str) -> str:
    return _STAGE_DISPLAY_LABELS.get(str(stage_name or "").strip(), str(stage_name or "-"))


def _artifact_type_label(artifact_type: str) -> str:
    return _ARTIFACT_TYPE_LABELS.get(str(artifact_type or "").strip(), str(artifact_type or "-"))


def _compact_stage_message(value: str) -> str:
    text = _ui_text(value).replace("\n", " ")
    if len(text) <= 140:
        return text
    return text[:137].rstrip() + "..."


def _parse_datetime(value: Any) -> datetime | None:
    if not value:
        return None
    if isinstance(value, datetime):
        return value
    text = str(value).strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except Exception:
        return None


def _seconds_between(start_value: Any, end_value: Any | None = None) -> int | None:
    start_dt = _parse_datetime(start_value)
    if not start_dt:
        return None
    end_dt = _parse_datetime(end_value)
    if not end_dt:
        end_dt = datetime.now(start_dt.tzinfo) if start_dt.tzinfo else datetime.now()
    return max(0, int((end_dt - start_dt).total_seconds()))


def _format_duration(seconds: int | None) -> str:
    if seconds is None:
        return "-"
    total = max(0, int(seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}h {minutes:02d}m"
    if minutes:
        return f"{minutes}m {secs:02d}s"
    return f"{secs}s"


def _stage_elapsed_seconds(row: dict) -> int | None:
    return _seconds_between(row.get("started_at"), row.get("finished_at"))


def _stage_eta_seconds(row: dict) -> int | None:
    status = str(row.get("status") or "").strip().lower()
    if status != "running":
        return 0 if status == "completed" else None
    progress = max(0, min(int(row.get("progress") or 0), 100))
    if progress <= 0 or progress >= 100:
        return None
    elapsed = _stage_elapsed_seconds(row)
    if elapsed is None or elapsed <= 0:
        return None
    estimated_total = int((elapsed * 100) / progress)
    return max(0, estimated_total - elapsed)


def _absolute_pipeline_progress(stage_rows: list[dict]) -> int:
    progress_value = 0
    for row in stage_rows:
        stage_start = int(row.get("progress_start") or 0)
        stage_end = int(row.get("progress_end") or stage_start)
        status = str(row.get("status") or "").strip().lower()
        if status == "completed":
            progress_value = max(progress_value, stage_end)
            continue
        stage_progress = max(0, min(int(row.get("progress") or 0), 100))
        span = max(0, stage_end - stage_start)
        absolute = stage_start + round((span * stage_progress) / 100)
        progress_value = max(progress_value, absolute)
    return max(0, min(progress_value, 100))


def _pipeline_elapsed_seconds(stage_rows: list[dict]) -> int | None:
    started = [
        parsed
        for parsed in (_parse_datetime(item.get("started_at")) for item in stage_rows)
        if parsed is not None
    ]
    if not started:
        return None
    earliest = min(started)
    now_dt = datetime.now(earliest.tzinfo) if earliest.tzinfo else datetime.now()
    return max(0, int((now_dt - earliest).total_seconds()))


def _pipeline_eta_seconds(stage_rows: list[dict]) -> int | None:
    progress_value = _absolute_pipeline_progress(stage_rows)
    if progress_value <= 0 or progress_value >= 100:
        return 0 if progress_value >= 100 else None
    elapsed = _pipeline_elapsed_seconds(stage_rows)
    if elapsed is None or elapsed <= 0:
        return None
    estimated_total = int((elapsed * 100) / progress_value)
    return max(0, estimated_total - elapsed)


def _baseline_map(rows: list[dict]) -> dict[str, dict]:
    return {str(item.get("stage_name") or ""): item for item in rows if item.get("stage_name")}


def _baseline_selected_seconds(stage_name: str, baseline_rows: list[dict]) -> int | None:
    item = _baseline_map(baseline_rows).get(stage_name)
    if not item:
        return None
    value = item.get("selected_seconds")
    if value is None:
        return None
    return max(0, int(value))


def _baseline_reference_label(stage_name: str, baseline_rows: list[dict]) -> str:
    item = _baseline_map(baseline_rows).get(stage_name)
    if not item:
        return "-"
    scope = str(item.get("selected_scope") or "none")
    if scope == "block":
        return f"Bloque x{int(item.get('block_samples') or 0)}"
    if scope == "profile":
        return f"Perfil doc x{int(item.get('profile_samples') or 0)}"
    if scope == "project":
        return f"Proyecto x{int(item.get('project_samples') or 0)}"
    return "-"


def _baseline_selected_rate(stage_name: str, baseline_rows: list[dict]) -> str:
    item = _baseline_map(baseline_rows).get(stage_name)
    if not item:
        return "-"
    value = item.get("selected_success_rate")
    if value is None:
        return "-"
    return f"{float(value):.1f}%"


def _baseline_selected_observations(stage_name: str, baseline_rows: list[dict]) -> str:
    item = _baseline_map(baseline_rows).get(stage_name)
    if not item:
        return "-"
    value = item.get("selected_avg_observations")
    if value is None:
        return "-"
    return f"{float(value):.1f}"


def _hybrid_stage_eta_seconds(row: dict, baseline_rows: list[dict]) -> int | None:
    status = str(row.get("status") or "").strip().lower()
    stage_name = str(row.get("stage_name") or "")
    baseline_seconds = _baseline_selected_seconds(stage_name, baseline_rows)

    if status == "completed":
        return 0
    if status in {"pending", "queued"}:
        return baseline_seconds

    elapsed = _stage_elapsed_seconds(row)
    dynamic_eta = _stage_eta_seconds(row)
    if status != "running":
        return dynamic_eta if dynamic_eta is not None else baseline_seconds

    progress = max(0, min(int(row.get("progress") or 0), 100))
    if elapsed is None or elapsed <= 0:
        return baseline_seconds if baseline_seconds is not None else dynamic_eta

    dynamic_total = None
    if dynamic_eta is not None:
        dynamic_total = elapsed + dynamic_eta

    if dynamic_total is not None and baseline_seconds is not None:
        if progress < 25:
            blended_total = round((dynamic_total * 0.35) + (baseline_seconds * 0.65))
        elif progress < 60:
            blended_total = round((dynamic_total * 0.55) + (baseline_seconds * 0.45))
        else:
            blended_total = round((dynamic_total * 0.75) + (baseline_seconds * 0.25))
        return max(0, blended_total - elapsed)

    if dynamic_eta is not None:
        return dynamic_eta
    return baseline_seconds


def _pipeline_baseline_total_seconds(baseline_rows: list[dict]) -> int | None:
    if not baseline_rows:
        return None
    memory_total = sum(
        value
        for value in (
            _baseline_selected_seconds("memory_extract", baseline_rows),
            _baseline_selected_seconds("memory_review", baseline_rows),
        )
        if value is not None
    )
    plan_total = sum(
        value
        for value in (
            _baseline_selected_seconds("plan_extract", baseline_rows),
            _baseline_selected_seconds("plan_review", baseline_rows),
        )
        if value is not None
    )
    compare_total = sum(
        value
        for value in (
            _baseline_selected_seconds("compare_review", baseline_rows),
            _baseline_selected_seconds("quality_gate", baseline_rows),
            _baseline_selected_seconds("final_report", baseline_rows),
        )
        if value is not None
    )
    if not any([memory_total, plan_total, compare_total]):
        return None
    return max(memory_total, plan_total) + compare_total


def _pipeline_hybrid_eta_seconds(stage_rows: list[dict], baseline_rows: list[dict]) -> int | None:
    elapsed = _pipeline_elapsed_seconds(stage_rows)
    absolute_progress = _absolute_pipeline_progress(stage_rows)
    dynamic_eta = _pipeline_eta_seconds(stage_rows)
    baseline_total = _pipeline_baseline_total_seconds(baseline_rows)

    if absolute_progress >= 100:
        return 0
    if elapsed is None or elapsed <= 0:
        return baseline_total

    dynamic_total = elapsed + dynamic_eta if dynamic_eta is not None else None
    if dynamic_total is not None and baseline_total is not None:
        if absolute_progress < 25:
            blended_total = round((dynamic_total * 0.3) + (baseline_total * 0.7))
        elif absolute_progress < 60:
            blended_total = round((dynamic_total * 0.5) + (baseline_total * 0.5))
        else:
            blended_total = round((dynamic_total * 0.7) + (baseline_total * 0.3))
        return max(0, blended_total - elapsed)
    if dynamic_eta is not None:
        return dynamic_eta
    if baseline_total is not None:
        return max(0, baseline_total - elapsed)
    return None


def _group_pipeline_stages(stage_rows: list[dict], *, active_model_label: str = "") -> list[dict[str, Any]]:
    grouped_rows: list[dict[str, Any]] = []
    for group_key, label, stage_names in _TOP_LEVEL_STAGE_GROUPS:
        rows = [row for row in stage_rows if row.get("stage_name") in stage_names]
        if not rows:
            continue

        statuses = [str(row.get("status") or "pending").strip().lower() for row in rows]
        if any(status == "failed" for status in statuses):
            summary_status = "failed"
        elif rows and all(status == "completed" for status in statuses):
            summary_status = "completed"
        elif any(status == "running" for status in statuses):
            summary_status = "running"
        elif any(status == "queued" for status in statuses):
            summary_status = "queued"
        else:
            summary_status = "pending"

        progress_values = [max(0, min(int(row.get("progress") or 0), 100)) for row in rows]
        progress_value = round(sum(progress_values) / len(progress_values)) if progress_values else 0

        model_labels: list[str] = []
        for row in rows:
            display = _format_model_display(row.get("model_name"), row.get("model_provider"))
            if display and display not in model_labels:
                model_labels.append(display)

        if active_model_label and group_key == "compare":
            models_text = active_model_label
        else:
            models_text = ", ".join(model_labels[:2]) or active_model_label or "-"

        message = ""
        for row in rows:
            log_text = _compact_stage_message(str(row.get("log_text") or ""))
            if log_text:
                message = log_text
                break

        grouped_rows.append(
            {
                "label": label,
                "status": summary_status,
                "progress": progress_value,
                "models": models_text,
                "message": message,
                "elapsed": _format_duration(sum(value for value in (_stage_elapsed_seconds(row) for row in rows) if value)),
                "eta": _format_duration(next((value for value in (_stage_eta_seconds(row) for row in rows) if value is not None), None)),
            }
        )
    return grouped_rows


def _format_run_timestamp(value: Any) -> str:
    if not value:
        return "-"
    text = str(value).replace("T", " ")
    return text[:19]


def _load_json_payload(path_value: Path | str | None) -> dict[str, Any]:
    if not path_value:
        return {}
    path = Path(path_value)
    if not path.exists() or not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return payload if isinstance(payload, dict) else {}


def _load_compare_review_payload(job_id: str | None) -> dict[str, Any]:
    if not job_id:
        return {}
    try:
        artifacts = load_job_artifacts(job_id, artifact_type="compare_review_json")
    except Exception:
        return {}
    for item in artifacts:
        payload = _load_json_payload(item.get("path"))
        if payload:
            return payload
    return {}


def _render_compare_origin_summary(
    observations: list[dict],
    *,
    selected_review_json_paths: dict[str, Path | None] | None = None,
    compare_review_payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    selected_review_json_paths = selected_review_json_paths or {}
    selected_memory_review = _load_json_payload(selected_review_json_paths.get("word"))
    selected_plan_review = _load_json_payload(selected_review_json_paths.get("cad"))
    if not selected_memory_review and not selected_plan_review:
        return {}

    summary = summarize_compare_observation_origins(observations, selected_memory_review, selected_plan_review)
    compare_review_payload = compare_review_payload or {}
    selected_context_total = int(compare_review_payload.get("selected_memory_observations_count") or 0) + int(
        compare_review_payload.get("selected_plan_observations_count") or 0
    )
    if selected_context_total <= 0:
        selected_context_total = int(summary.get("selected_memory_observations_count") or 0) + int(
            summary.get("selected_plan_observations_count") or 0
        )

    current_run_total = int(compare_review_payload.get("memory_observations_count") or 0) + int(
        compare_review_payload.get("plan_observations_count") or 0
    )

    with st.container(border=True):
        st.markdown("**Procedencia de hallazgos**")
        summary_cols = st.columns(4)
        summary_cols[0].metric("Relacionados al JSON", int(summary.get("from_selected") or 0))
        summary_cols[1].metric("Nuevos en esta corrida", int(summary.get("from_new") or 0))
        summary_cols[2].metric("Hallazgos del JSON usado", selected_context_total)
        summary_cols[3].metric("Hallazgos de la corrida nueva", current_run_total)

        if compare_review_payload.get("supplemental_context_used"):
            st.caption(
                "La compatibilizacion mezclo el JSON seleccionado con la corrida nueva. "
                "La etiqueta visual marca como 'Relacionado al JSON' toda observacion final que coincide con un hallazgo semilla del JSON elegido."
            )
        else:
            st.caption(
                "La etiqueta visual usa coincidencia con el JSON seleccionado para distinguir hallazgos relacionados con ese contexto frente a los nuevos de esta corrida."
            )
    return summary


def _render_stage_artifacts_panel(job_id: str) -> None:
    try:
        artifacts = load_job_artifacts(job_id)
    except Exception:
        artifacts = []

    st.markdown("**Archivos generados por etapas**")
    if not artifacts:
        st.caption("Todavia no hay archivos intermedios o finales registrados para este analisis.")
        return

    by_stage: dict[str, list[dict]] = {}
    for item in artifacts:
        stage_name = str(item.get("stage_name") or "pipeline")
        by_stage.setdefault(stage_name, []).append(item)

    for stage_name, stage_items in by_stage.items():
        st.caption(_stage_display_label(stage_name))
        for index, item in enumerate(stage_items[:8], start=1):
            path = Path(str(item.get("path") or ""))
            row = st.columns([2.2, 1.2, 1.1, 0.9])
            row[0].caption(path.name if path.name else f"Archivo {index}")
            row[1].caption(_artifact_type_label(str(item.get("artifact_type") or "")))
            row[2].caption(_format_run_timestamp(item.get("created_at")))
            if path.exists():
                row[3].download_button(
                    "Descargar",
                    data=path.read_bytes(),
                    file_name=path.name,
                    mime=str(item.get("mime_type") or "application/octet-stream"),
                    use_container_width=True,
                    key=f"artifact_{job_id}_{item.get('id')}_{index}",
                )
            else:
                row[3].caption("No disponible")
        st.divider()


def _render_pipeline_operations_panel(job_id: str, stage_rows: list[dict]) -> None:
    try:
        queue_info = load_pipeline_queue_health()
    except Exception:
        queue_info = {"available": False, "backend": "redis", "error": "No se pudo leer la cola."}

    try:
        baseline_rows = load_job_stage_baselines(job_id)
    except Exception:
        baseline_rows = []

    try:
        event_rows = load_job_events(job_id)
    except Exception:
        event_rows = []

    st.markdown("**Operacion del pipeline**")
    queue_cols = st.columns([1.2, 1.4, 2.6])
    queue_cols[0].caption("Cola")
    queue_cols[1].caption("Disponible" if queue_info.get("available") else "No disponible")
    queue_cols[2].caption(str(queue_info.get("redis_url") or queue_info.get("error") or "-"))

    overall_progress = _absolute_pipeline_progress(stage_rows)
    overall_elapsed = _pipeline_elapsed_seconds(stage_rows)
    overall_eta = _pipeline_hybrid_eta_seconds(stage_rows, baseline_rows)
    baseline_total = _pipeline_baseline_total_seconds(baseline_rows)
    if stage_rows:
        resume_cols = st.columns(4)
        resume_cols[0].caption(f"Avance global: {overall_progress}%")
        resume_cols[1].caption(f"Tiempo transcurrido: {_format_duration(overall_elapsed)}")
        resume_cols[2].caption(f"ETA estimada: {_format_duration(overall_eta)}")
        resume_cols[3].caption(f"Base historica: {_format_duration(baseline_total)}")
        st.caption("Perfil doc = tipo de revision + cantidad de archivos + rango de peso similar.")

    queue_sizes = queue_info.get("queues") or {}
    if queue_sizes:
        queue_table = [
            {"Cola": name, "Pendientes": int(size)}
            for name, size in sorted(queue_sizes.items(), key=lambda item: item[0])
        ]
        st.dataframe(pd.DataFrame(queue_table), use_container_width=True, hide_index=True)

    if stage_rows:
        st.markdown("**Etapas tecnicas activas**")
        stage_table = []
        for row in stage_rows:
            stage_table.append(
                {
                    "Etapa": _stage_display_label(str(row.get("stage_name") or "")),
                    "Estado": _stage_status_label(str(row.get("status") or "")),
                    "Progreso": f"{int(row.get('progress') or 0)}%",
                    "Tiempo": _format_duration(_stage_elapsed_seconds(row)),
                    "ETA": _format_duration(_hybrid_stage_eta_seconds(row, baseline_rows)),
                    "Base": _baseline_reference_label(str(row.get("stage_name") or ""), baseline_rows),
                    "Cola": str(row.get("queue_name") or "-"),
                    "Worker": str(row.get("worker_name") or "-"),
                    "Modelo": str(row.get("model_name") or "-"),
                }
            )
        st.dataframe(pd.DataFrame(stage_table), use_container_width=True, hide_index=True)

    if baseline_rows:
        st.markdown("**Rendimiento historico por etapa**")
        history_table = []
        for row in baseline_rows:
            if int(row.get("selected_samples") or 0) <= 0:
                continue
            history_table.append(
                {
                    "Etapa": _stage_display_label(str(row.get("stage_name") or "")),
                    "Base": _baseline_reference_label(str(row.get("stage_name") or ""), baseline_rows),
                    "Dur med": _format_duration(
                        int(row.get("selected_seconds") or 0) if row.get("selected_seconds") is not None else None
                    ),
                    "Exito hist": _baseline_selected_rate(str(row.get("stage_name") or ""), baseline_rows),
                    "Obs hist": _baseline_selected_observations(str(row.get("stage_name") or ""), baseline_rows),
                    "Muestras": int(row.get("selected_samples") or 0),
                }
            )
        if history_table:
            st.dataframe(pd.DataFrame(history_table), use_container_width=True, hide_index=True)

    st.markdown("**Eventos recientes**")
    if not event_rows:
        st.caption("Todavia no hay eventos recientes para este analisis.")
        return

    events_table = []
    for item in event_rows[:12]:
        events_table.append(
            {
                "Fecha": _format_run_timestamp(item.get("created_at")),
                "Etapa": _stage_display_label(str(item.get("stage_name") or "pipeline")),
                "Nivel": str(item.get("level") or "-").upper(),
                "Mensaje": _compact_stage_message(str(item.get("message") or "")) or "-",
            }
        )
    st.dataframe(pd.DataFrame(events_table), use_container_width=True, hide_index=True)


def _render_feedback_panel(job_id: str, stage_rows: list[dict]) -> None:
    try:
        feedback_rows = load_job_feedback(job_id)
    except Exception:
        feedback_rows = []

    candidate_stage_names = [str(item.get("stage_name") or "") for item in stage_rows if item.get("stage_name")]
    stage_options = []
    for stage_name in candidate_stage_names or ["memory_review", "plan_review", "compare_review", "final_report"]:
        if stage_name and stage_name not in stage_options:
            stage_options.append(stage_name)

    st.markdown("**Validacion humana**")
    with st.form(f"feedback_form_{job_id}"):
        form_cols = st.columns([1.3, 1, 1])
        selected_stage = form_cols[0].selectbox(
            "Etapa",
            options=stage_options,
            format_func=_stage_display_label,
            key=f"feedback_stage_{job_id}",
        )
        verdict_label = form_cols[1].selectbox(
            "Resultado",
            options=["Aprobado", "Corregir"],
            key=f"feedback_verdict_{job_id}",
        )
        score_value = form_cols[2].selectbox(
            "Puntaje",
            options=[5.0, 4.5, 4.0, 3.5, 3.0, 2.5, 2.0, 1.0],
            key=f"feedback_score_{job_id}",
        )
        notes_value = st.text_area(
            "Notas",
            placeholder="Comentario tecnico breve sobre esta etapa.",
            key=f"feedback_notes_{job_id}",
        )
        submitted = st.form_submit_button("Guardar validacion", use_container_width=True)

    if submitted:
        response = submit_job_feedback(
            job_id,
            stage_name=selected_stage,
            reviewer_user=str(st.session_state.get("usuario") or "usuario"),
            accepted=verdict_label == "Aprobado",
            score=float(score_value),
            notes=(notes_value or "").strip() or None,
        )
        if response.get("error"):
            st.error(str(response["error"]))
        else:
            st.success("Validacion guardada.")
            st.rerun()

    if feedback_rows:
        feedback_table = []
        for item in feedback_rows[:10]:
            feedback_table.append(
                {
                    "Etapa": _stage_display_label(str(item.get("stage_name") or "")),
                    "Usuario": str(item.get("reviewer_user") or "-"),
                    "Resultado": "Aprobado" if bool(item.get("accepted")) else "Corregir",
                    "Puntaje": item.get("score") if item.get("score") is not None else "-",
                    "Notas": _compact_stage_message(str(item.get("notes") or "")) or "-",
                    "Fecha": _format_run_timestamp(item.get("created_at")),
                }
            )
        st.dataframe(pd.DataFrame(feedback_table), use_container_width=True, hide_index=True)
    else:
        st.caption("Todavia no hay validaciones humanas para este analisis.")


def _render_llm_activity_panel(job_id: str, *, expanded: bool) -> None:
    try:
        stage_rows = load_job_stages(job_id)
    except Exception:
        stage_rows = []

    try:
        llm_runs = load_job_llm_runs(job_id)
    except Exception:
        llm_runs = []

    with st.expander("Seguimiento IA por etapas", expanded=expanded):
        st.caption("Actualizacion automatica cada 5 segundos mientras el analisis trabaja en segundo plano.")
        active_model_label = _selected_analysis_model_label(stage_rows, llm_runs)

        grouped_rows = _group_pipeline_stages(stage_rows, active_model_label=active_model_label)
        if grouped_rows:
            header_cols = st.columns([2.8, 1.1, 1.9, 0.7, 0.9, 0.9])
            header_cols[0].caption("Etapa")
            header_cols[1].caption("Estado")
            header_cols[2].caption("Modelo")
            header_cols[3].caption("Avance")
            header_cols[4].caption("Tiempo")
            header_cols[5].caption("ETA")
            for row in grouped_rows:
                cols = st.columns([2.8, 1.1, 1.9, 0.7, 0.9, 0.9])
                cols[0].markdown(f"**{row['label']}**")
                cols[1].caption(_stage_status_label(row["status"]))
                cols[2].caption(row["models"])
                cols[3].caption(f"{row['progress']}%")
                cols[4].caption(row["elapsed"])
                cols[5].caption(row["eta"])
                st.progress(max(0, min(int(row["progress"]), 100)) / 100)
                if row["message"]:
                    st.caption(row["message"])
        else:
            st.info("El backend aun no publico etapas detalladas para este analisis.")

        st.markdown("**Actividad LLM reciente**")
        if not llm_runs:
            st.caption(f"Modelo activo de esta corrida: {active_model_label}")
            st.caption("Todavia no hay corridas IA registradas. Apareceran aqui apenas una etapa empiece a consultar el modelo.")
            return

        latency_values = [int(item.get("latency_ms") or 0) for item in llm_runs if item.get("latency_ms")]
        failed_runs = sum(1 for item in llm_runs if str(item.get("status") or "").strip().lower() == "failed")
        avg_latency = round(sum(latency_values) / len(latency_values)) if latency_values else 0
        st.caption(
            f"Corridas IA: {len(llm_runs)} | errores: {failed_runs} | latencia media: {avg_latency} ms"
        )

        llm_rows = []
        for item in llm_runs[:10]:
            llm_rows.append(
                {
                    "Etapa": _stage_display_label(str(item.get("stage_name") or "-")),
                    "Prompt": str(item.get("prompt_version") or "-"),
                    "Modelo": str(item.get("model_name") or "-"),
                    "Proveedor": str(item.get("provider") or "-"),
                    "Estado": _stage_status_label(str(item.get("status") or "-")),
                    "Latencia ms": int(item.get("latency_ms") or 0),
                    "Tokens in": int(item.get("input_tokens") or 0),
                    "Tokens out": int(item.get("output_tokens") or 0),
                    "Hora": _format_run_timestamp(item.get("created_at")),
                }
            )

        st.dataframe(pd.DataFrame(llm_rows), use_container_width=True, hide_index=True)
        _render_pipeline_operations_panel(job_id, stage_rows)
        _render_stage_artifacts_panel(job_id)
        _render_feedback_panel(job_id, stage_rows)


def load_backend_analysis(job_id: str):
    if not backend_disponible():
        return None
    if backend_api_disponible():
        try:
            return _backend_json("GET", f"/api/v1/jobs/{job_id}", timeout=10)
        except Exception:
            return None
    return analysis_service.load_job_status(job_id)


@st.fragment(run_every=5)
def render_analysis_progress():
    job_id = str(st.session_state.get("job_id") or "").strip()
    if not job_id:
        return

    root = st.empty()
    with root.container():
        data = load_backend_analysis(job_id) or {}

        estado = data.get("estado", "procesando")
        if not st.session_state.get("analizando") and estado not in {"procesando", "error"}:
            return
        if estado == "procesando":
            st.session_state.analizando = True

        progreso_val = min(int(data.get("progreso", 5)), 100)
        estado_texto = _ui_text(data.get("estado_texto"), "Procesando...")
        log_txt = repair_text(data.get("log") or "").strip()

        elapsed_str = ""
        try:
            if data.get("fecha_inicio"):
                from datetime import datetime as _dt
                elapsed = (_dt.now() - _dt.fromisoformat(data["fecha_inicio"])).total_seconds()
                mins, secs = divmod(int(elapsed), 60)
                elapsed_str = f"{mins}m {secs}s"
        except Exception:
            pass

        worker_activo = bool(data.get("worker_vivo", estado != "procesando"))

        render_panel_title("Analisis IA en curso", estado_texto)
        render_study_stat_strip(
            [
                ("Avance", f"{progreso_val}%"),
                ("Tiempo", elapsed_str or "-"),
                ("Worker", "Activo" if worker_activo else "Sin senal"),
                ("Job", str(job_id)[:8]),
            ]
        )
        st.progress(progreso_val / 100)

        if estado == "completado":
            st.success(estado_texto)
            if log_txt:
                st.caption("Log final")
                st.code(log_txt[-5000:], language=None)
            st.session_state.observaciones = data.get("observaciones", [])
            st.session_state.analizando = False
            return

        if estado == "error":
            st.error(f"Error: {data.get('error', estado_texto)}")
            if log_txt:
                st.caption("Log del error")
                st.code(log_txt[-5000:], language=None)
            st.session_state.analizando = False
            return

        st.info(estado_texto)
        _render_llm_activity_panel(job_id, expanded=True)

        from datetime import datetime as _dt
        avisos = st.session_state.setdefault("avisos_condicionantes", [])
        ultima_act_str = data.get("ultima_actividad", "")
        fecha_inicio_str = data.get("fecha_inicio", "")
        paralizado = False
        seg_sin_actividad = None
        try:
            ref = _dt.fromisoformat(ultima_act_str) if ultima_act_str else (
                _dt.fromisoformat(fecha_inicio_str) if fecha_inicio_str else None
            )
            if ref:
                seg_sin_actividad = (_dt.now() - ref).total_seconds()
                if seg_sin_actividad > 120:
                    paralizado = True
        except Exception:
            pass

        if paralizado and seg_sin_actividad is not None:
            mins_par = int(seg_sin_actividad // 60)
            aviso_msg = f"[{_dt.now().strftime('%H:%M:%S')}] Sin actividad {mins_par}m: el backend IA puede estar procesando o haberse detenido."
            if not avisos or avisos[-1] != aviso_msg:
                avisos.append(aviso_msg)
                if len(avisos) > 20:
                    avisos.pop(0)

        if avisos:
            st.caption("Avisos condicionantes")
            for av in reversed(avisos[-5:]):
                if "paralizado" in av.lower() or "sin actividad" in av.lower() or "detenido" in av.lower():
                    st.warning(av)
                else:
                    st.info(av)

        if paralizado:
            mins_p = int(seg_sin_actividad // 60) if seg_sin_actividad else 0
            st.warning(
                f"Proceso posiblemente paralizado: sin actividad hace {mins_p}m. "
                "Si supera 30 minutos sin cambio, cancela y vuelve a intentar."
            )

        if log_txt:
            st.caption("Log en tiempo real")
            st.code(log_txt[-5000:], language=None)
        else:
            st.caption("El backend IA esta procesando. Los modelos grandes pueden tardar varios minutos.")

        col1, col2, col3 = st.columns(3)
        with col1:
            if st.button("Actualizar estado", use_container_width=True, key="btn_refresh_analysis"):
                st.rerun()
        with col2:
            if avisos and st.button("Limpiar avisos", use_container_width=True, key="btn_clear_avisos"):
                st.session_state.avisos_condicionantes = []
                st.rerun()
        with col3:
            if st.button("Cancelar analisis", use_container_width=True, key="btn_cancel_analysis"):
                cancel_analysis_job(job_id)
                st.session_state.analizando = False
                st.session_state.avisos_condicionantes = []
                st.rerun(scope="app")


def render_observations(
    backend_ok: bool,
    *,
    selected_review_json_paths: dict[str, Path | None] | None = None,
):
    observations = st.session_state.get("observaciones", [])
    job_id = str(st.session_state.get("job_id") or "").strip()
    job_data = load_backend_analysis(job_id) if backend_ok and job_id else {}
    job_state = str((job_data or {}).get("estado") or "").strip().lower()

    if job_state == "procesando":
        return

    evidences = []
    report_bytes = b""
    if backend_ok and job_id and job_state == "completado":
        evidences = load_job_evidences(job_id)
        report_bytes = load_job_report_bytes(job_id) or b""

    if job_state == "error" and not observations:
        st.divider()
        render_panel_title("Resultado de compatibilizacion")
        st.error(_ui_multiline_text((job_data or {}).get("error") or (job_data or {}).get("estado_texto") or "La compatibilizacion fallo."))
        error_log = _ui_multiline_text((job_data or {}).get("log"))
        if error_log:
            st.caption("Detalle tecnico")
            st.code(error_log[-5000:], language=None)
        return

    if not observations and not evidences and not report_bytes:
        return

    origin_summary = None
    if observations:
        st.divider()
        render_panel_title("Observaciones detectadas", f"Total visible: {len(observations)}")
        compare_review_payload = _load_compare_review_payload(st.session_state.get("job_id"))
        origin_summary = _render_compare_origin_summary(
            observations,
            selected_review_json_paths=selected_review_json_paths,
            compare_review_payload=compare_review_payload,
        )

        severity_order = {
            "critico": 0,
            "critico ": 0,
            "alta": 1,
            "alto": 1,
            "media": 2,
            "medio": 2,
            "baja": 3,
            "bajo": 3,
        }
        sorted_observations = sorted(
            observations,
            key=lambda item: severity_order.get((item.get("severidad") or "media").lower(), 9),
        )

        filter_columns = st.columns(4)
        selected_filter = filter_columns[0].radio(
            "Filtrar",
            ["Todos", "Alta", "Media", "Baja"],
            horizontal=True,
            label_visibility="collapsed",
        )

        if selected_filter != "Todos":
            sorted_observations = [
                item
                for item in sorted_observations
                if selected_filter.lower() in (item.get("severidad") or "").lower()
            ]

        severity_icon = {
            "alta": "[ALTA]",
            "alto": "[ALTA]",
            "critico": "[CRITICO]",
            "media": "[MEDIA]",
            "medio": "[MEDIA]",
            "baja": "[BAJA]",
            "bajo": "[BAJA]",
        }

        for index, observation in enumerate(sorted_observations, start=1):
            severity = (observation.get("severidad") or "media").lower()
            title = _ui_text(observation.get("titulo_ia") or observation.get("titulo"), f"Observacion {index}")
            label = f"{severity_icon.get(severity, '[OBS]')} {index:02d}. {title} - {severity.upper()}"

            with st.expander(label):
                origin = ""
                if origin_summary:
                    origin = str(origin_summary.get("origin_by_key", {}).get(observation_origin_key(observation)) or "")
                if origin == "selected_json":
                    st.caption("Procedencia estimada: relacionado al JSON seleccionado")
                elif origin == "new_run":
                    st.caption("Procedencia estimada: detectado en la corrida nueva")

                elemento = _ui_text(observation.get("elemento"))
                location = _ui_text(observation.get("ubicacion"), "Ver documento")
                description = _ui_multiline_text(observation.get("resumen_ia") or observation.get("descripcion"))
                recommendation = _ui_multiline_text(observation.get("recomendacion_ia") or observation.get("recomendacion"))
                obs_type = _ui_text(observation.get("tipo"))
                memoria = _ui_multiline_text(observation.get("memoria_calculo"))
                plano = _ui_multiline_text(observation.get("plano_cad"))
                estado_obs = _ui_text(observation.get("estado_obs") or observation.get("estado")).upper()

                if elemento:
                    st.markdown(f"**Elemento:** `{elemento}`")
                if location and location != "Ver documento":
                    st.caption(f"Ubicacion: {location}")
                if obs_type:
                    st.caption(f"Tipo: {obs_type}")

                if memoria or plano:
                    col_m, col_p = st.columns(2)
                    with col_m:
                        st.markdown("**Memoria de calculo**")
                        st.info(memoria or "-")
                    with col_p:
                        st.markdown("**Plano CAD**")
                        st.info(plano or "-")

                if estado_obs:
                    _estado_colors = {
                        "CONFORME": "success",
                        "NO CONFORME": "error",
                        "OBSERVACION": "warning",
                    }
                    _fn = getattr(st, _estado_colors.get(estado_obs, "info"))
                    _fn(f"Estado: {estado_obs}")

                if description:
                    for line in description.split("\n"):
                        line = line.strip()
                        if line:
                            st.write(line)
                if recommendation:
                    st.warning(f"Correccion / recomendacion: {recommendation}")

    if backend_ok and job_id:
        if evidences:
            st.divider()
            render_panel_title("Evidencia visual automatica")
            for evidence in evidences:
                image_path = evidence.get("path") or ""
                if not image_path or not Path(image_path).exists():
                    continue
                st.markdown(f"**{_ui_text(evidence.get('label') or Path(image_path).name)}**")
                st.image(image_path, use_container_width=True)

        final_report_file = None
        if job_id:
            report_artifacts = load_job_artifacts(job_id, artifact_type="final_report_docx")
            if not report_artifacts:
                report_artifacts = load_job_artifacts(job_id, artifact_type="report_docx")
            for artifact in report_artifacts:
                artifact_path = str((artifact or {}).get("path") or "").strip()
                if artifact_path and Path(artifact_path).exists():
                    final_report_file = Path(artifact_path)
                    break

        if report_bytes or final_report_file:
            st.divider()
            render_panel_title("Informe final")
            if final_report_file is not None:
                _render_open_word_action(
                    st.container(),
                    "Abrir informe final en Word",
                    final_report_file,
                    key=f"open_report_{job_id}",
                )
            elif report_bytes:
                st.download_button(
                    "Descargar informe Word",
                    data=report_bytes,
                    file_name=f"Informe_{job_id}.docx",
                    mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    key=f"download_report_{job_id}",
                    use_container_width=True,
                )


def render_project_blocks_home() -> None:
    _render_project_blocks_home_view(globals())


def render_block_analysis_workspace() -> None:
    _render_block_analysis_workspace_view(globals())
