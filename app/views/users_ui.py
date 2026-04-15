import streamlit as st
import pandas as pd
import json
import base64
import psycopg
from typing import Any
from pathlib import Path

from app.core.auth import get_conn, _revocar_token_sesion
from app.core.api_client import (
    backend_api_disponible,
    _backend_json,
    _IA_DISPONIBLE,
    LUNA_API_URL,
    OLLAMA_API_URL,
    LUNA_LLM_PROVIDER,
    LUNA_LLM_MODEL,
    LUNA_LLM_MODELS,
    http_req,
)
from app.views.study_support import (
    build_user_pc_map,
    compact_text,
    extension_readability_label,
    load_stable_computers_for_ui,
    user_access_key,
    user_compare_key,
)
from app.views_session import render_session_topbar as _render_session_topbar_view
from luna import analysis_service
from luna.monitoring import (
    load_agent_heartbeats,
    load_workstation_activity,
    merge_lan_computers_with_agents,
)

def stable_ui_key(seed: str) -> str:
    import hashlib
    # Only for simple short hashes used in UI keys
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:12]

from app.views.components import *


def render_session_topbar():
    _render_session_topbar_view(globals())


def render_user_file_access_list(file_rows, key_prefix=""):
    if not file_rows:
        st.info("No hay archivos reportados para este usuario.")
        return

    key_base = stable_ui_key(f"files-master|{key_prefix}")
    file_table_rows = [
        {
            "N": index + 1,
            "Archivo": row.get("archivo") or "archivo sin nombre",
            "Proyecto": row.get("proyecto") or "sin proyecto",
            "Tipo": row.get("extension") or "-",
            "Lectura": extension_readability_label(row.get("extension")),
            "Origen": row.get("origen") or "-",
            "Fecha": row.get("fecha") or "",
            "Accion": row.get("accion") or "",
            "Tamano": row.get("tamano_bytes") or "",
            "Ruta": row.get("ruta") or "Ruta no reportada",
        }
        for index, row in enumerate(file_rows)
    ]

    extensions = sorted({row["Tipo"] for row in file_table_rows if row["Tipo"] and row["Tipo"] != "-"})
    origins = sorted({row["Origen"] for row in file_table_rows if row["Origen"] and row["Origen"] != "-"})
    filter_cols = st.columns([2, 1, 1])
    file_query = filter_cols[0].text_input(
        "Buscar archivo",
        value="",
        placeholder="archivo, proyecto o ruta",
        key=f"file_master_search_{key_base}",
    ).strip().lower()
    extension_filter = filter_cols[1].selectbox(
        "Tipo",
        ["Todos"] + extensions,
        key=f"file_master_type_{key_base}",
    )
    origin_filter = filter_cols[2].selectbox(
        "Origen",
        ["Todos"] + origins,
        key=f"file_master_origin_{key_base}",
    )

    filtered_rows = []
    for row in file_table_rows:
        search_text = " ".join(str(value or "") for value in row.values()).lower()
        if file_query and file_query not in search_text:
            continue
        if extension_filter != "Todos" and row["Tipo"] != extension_filter:
            continue
        if origin_filter != "Todos" and row["Origen"] != origin_filter:
            continue
        filtered_rows.append(row)

    action_cols = st.columns([1, 1, 2])
    action_cols[0].caption(f"{len(filtered_rows)} / {len(file_table_rows)} archivos")
    with action_cols[1]:
        render_csv_download(
            "Exportar",
            filtered_rows,
            "luna_archivos_filtrados.csv",
            key=f"download_filtered_files_{key_base}",
        )
    if not filtered_rows:
        st.warning("No hay archivos con esos filtros.")
        return

    selection = st.dataframe(
        filtered_rows,
        width="stretch",
        hide_index=True,
        on_select="rerun",
        selection_mode="single-row",
        key=f"file_master_table_{key_base}",
        column_order=["N", "Archivo", "Proyecto", "Tipo", "Lectura", "Origen", "Fecha", "Accion", "Tamano"],
        column_config={
            "N": st.column_config.NumberColumn("N", width="small"),
            "Archivo": st.column_config.TextColumn("Archivo", width="large"),
            "Proyecto": st.column_config.TextColumn("Proyecto", width="medium"),
            "Tipo": st.column_config.TextColumn("Tipo", width="small"),
            "Lectura": st.column_config.TextColumn("Lectura", width="small"),
            "Origen": st.column_config.TextColumn("Origen", width="small"),
            "Fecha": st.column_config.TextColumn("Fecha", width="medium"),
            "Accion": st.column_config.TextColumn("Accion", width="small"),
            "Tamano": st.column_config.TextColumn("Tamano", width="small"),
        },
    )
    selected_indexes = getattr(selection.selection, "rows", []) if selection else []
    if selected_indexes:
        selected = filtered_rows[selected_indexes[0]]
        st.markdown("**Archivo seleccionado**")
        detail_cols = st.columns(4)
        detail_cols[0].markdown(f"**Archivo**  \n{selected['Archivo']}")
        detail_cols[1].markdown(f"**Proyecto**  \n{selected['Proyecto']}")
        detail_cols[2].markdown(f"**Tipo**  \n{selected['Tipo']}")
        detail_cols[3].markdown(f"**Lectura**  \n{selected['Lectura']}")
        st.markdown("**Ruta completa de acceso**")
        st.code(selected["Ruta"], language="text")


def render_selected_user_access(selected_user, activity, key_prefix=""):
    user_key = stable_ui_key(key_prefix or user_access_key(selected_user))
    user_name = selected_user.get("usuario") or "sin usuario"
    user_session = selected_user.get("sesion") or "sin estado"
    st.markdown(f"**{user_name}** - {user_session}")
    browser_rows = selected_user.get("navegadores_ventanas_lista") or []
    window_rows = selected_user.get("ventanas_visibles_lista") or []
    work_rows = selected_user_activity_rows(activity, selected_user)
    current_content_rows = selected_user.get("contenido_actual_lista") or []
    file_rows = normalize_user_file_rows(work_rows, current_content_rows)
    browser_display_rows = [
        {
            "Navegador": item.get("navegador") or "navegador",
            "Titulo visible": compact_text(item.get("titulo") or "sin titulo", 180),
        }
        for item in browser_rows[:50]
    ]
    window_display_rows = [
        {
            "Programa": item.get("programa") or "programa",
            "Ventana": compact_text(item.get("titulo") or "sin titulo", 180),
            "PID": item.get("pid") or "",
        }
        for item in window_rows[:50]
    ]

    if selected_user.get("sesion") != "activa":
        st.info("Este usuario esta registrado en la PC, pero no tiene sesion abierta ahora.")

    if get_data_level() == "extraccion":
        export_cols = st.columns(3)
        with export_cols[0]:
            render_csv_download(
                "Exportar paginas",
                browser_display_rows,
                f"{user_name}_paginas.csv",
                key=f"download_user_pages_{user_key}",
            )
        with export_cols[1]:
            render_csv_download(
                "Exportar ventanas",
                window_display_rows,
                f"{user_name}_ventanas.csv",
                key=f"download_user_windows_{user_key}",
            )
        with export_cols[2]:
            render_csv_download(
                "Exportar archivos",
                file_rows,
                f"{user_name}_archivos.csv",
                key=f"download_user_files_{user_key}",
            )

    user_tabs = st.tabs([f"Paginas ({len(browser_rows)})", f"Ventanas ({len(window_rows)})", f"Archivos ({len(file_rows)})"])
    with user_tabs[0]:
        if browser_rows:
            st.dataframe(
                browser_display_rows,
                width="stretch",
                hide_index=True,
                column_config={
                    "Navegador": st.column_config.TextColumn("Navegador", width="small"),
                    "Titulo visible": st.column_config.TextColumn("Titulo visible", width="large"),
                },
            )
        else:
            st.info("No hay paginas visibles reportadas por el agente para este usuario.")

    with user_tabs[1]:
        if window_rows:
            st.dataframe(
                window_display_rows,
                width="stretch",
                hide_index=True,
                column_config={
                    "Programa": st.column_config.TextColumn("Programa", width="small"),
                    "Ventana": st.column_config.TextColumn("Ventana", width="large"),
                    "PID": st.column_config.TextColumn("PID", width="small"),
                },
            )
        else:
            st.info("No hay ventanas reportadas por el agente para este usuario.")

    with user_tabs[2]:
        if file_rows:
            render_user_file_access_list(file_rows, key_prefix=user_key)
        if work_rows:
            if st.toggle("Ver historial de cambios", value=False, key=f"toggle_user_history_{user_key}"):
                st.dataframe(
                    work_rows,
                    width="stretch",
                    hide_index=True,
                    column_config={
                        "hora": st.column_config.TextColumn("Hora"),
                        "accion": st.column_config.TextColumn("Accion"),
                        "proyecto": st.column_config.TextColumn("Proyecto"),
                        "archivo": st.column_config.TextColumn("Archivo"),
                        "extension": st.column_config.TextColumn("Tipo"),
                        "ruta": st.column_config.TextColumn("Ruta"),
                    },
                )
        if not file_rows:
            st.info(
                "Aun no hay archivos reportados para este usuario. "
                "El agente vigila Escritorio, Documentos, Descargas y OneDrive si existen."
            )


def find_user_detail_row(ip_address, pc_name, user_name):
    try:
        with get_conn() as conn:
            agents = load_agent_heartbeats(conn)
            activity = load_workstation_activity(conn, limit=1000)
    except psycopg.Error as exc:
        return None, [], [], f"No se pudo cargar el detalle del usuario: {exc}"

    merged_lan = merge_lan_computers_with_agents(load_stable_computers_for_ui(), agents)
    user_rows = build_user_pc_map(merged_lan, activity)
    ip_key = user_compare_key(ip_address)
    pc_key = user_compare_key(pc_name)
    user_key = user_compare_key(user_name)
    pc_user_rows = [
        row
        for row in user_rows
        if user_compare_key(row.get("ip")) == ip_key
        and user_compare_key(row.get("pc")) == pc_key
    ]
    if not pc_user_rows:
        pc_user_rows = [
            row
            for row in user_rows
            if user_compare_key(row.get("ip")) == ip_key
            or user_compare_key(row.get("pc")) == pc_key
        ]

    selected = next(
        (
            row
            for row in pc_user_rows
            if user_compare_key(row.get("usuario")) == user_key
        ),
        None,
    )
    if not selected:
        selected = next(
            (
                row
                for row in user_rows
                if user_compare_key(row.get("usuario")) == user_key
                and (user_compare_key(row.get("ip")) == ip_key or user_compare_key(row.get("pc")) == pc_key)
            ),
            None,
        )
    if not selected and pc_user_rows:
        selected = pc_user_rows[0]

    return selected, pc_user_rows, activity, ""


def render_user_detail_window():
    render_study_css()
    ip_address = st.query_params.get("ip", "")
    pc_name = st.query_params.get("pc", "")
    user_name = st.query_params.get("user", "")

    render_session_topbar()
    selected_user, pc_user_rows, activity, error_message = find_user_detail_row(ip_address, pc_name, user_name)
    if error_message:
        st.error(error_message)
        return
    if not selected_user:
        st.warning("No encontre el usuario seleccionado en los reportes actuales.")
        return

    display_pc = selected_user.get("pc") or pc_name or "sin nombre"
    display_ip = selected_user.get("ip") or ip_address or "sin IP"
    render_panel_title(f"PC: {display_pc}")
    render_study_stat_strip(
        [
            ("IP", display_ip),
            ("Usuarios", len(pc_user_rows)),
            ("Activos", sum(1 for row in pc_user_rows if row.get("sesion") == "activa")),
        ]
    )
    st.link_button("Volver a LUNA", "?", use_container_width=False)

    render_panel_title("Usuarios de esta PC")
    user_grid = st.columns(3)
    for index, row in enumerate(pc_user_rows):
        row_key = user_access_key(row)
        selected_key = user_access_key(selected_user)
        with user_grid[index % 3].container(border=True):
            st.markdown(f"**{row.get('usuario') or 'sin usuario'}**")
            st.caption(row.get("sesion") or "sin estado")
            st.link_button(
                "Ver actividad y archivos",
                user_detail_url(row),
                use_container_width=True,
                type="primary" if row_key == selected_key else "secondary",
            )

    st.divider()
    render_selected_user_access(selected_user, activity, key_prefix=f"user_detail_{user_access_key(selected_user)}")


def format_admin_timestamp(value) -> str:
    if not value:
        return ""
    return str(value).split(".")[0]


@st.cache_data(ttl=60, show_spinner=False)
def _get_available_models() -> list:
    if backend_api_disponible():
        try:
            payload = _backend_json("GET", "/api/v1/models", timeout=5)
            return payload.get("items", []) or []
        except Exception:
            pass
    if _IA_DISPONIBLE:
        try:
            return analysis_service.list_available_models()
        except Exception:
            pass
    if LUNA_LLM_PROVIDER in {"openai", "openai_compatible", "cloud", "api"}:
        models = list(LUNA_LLM_MODELS)
        if LUNA_LLM_MODEL and LUNA_LLM_MODEL not in models:
            models.insert(0, LUNA_LLM_MODEL)
        return models
    try:
        resp = http_req.get(f"{OLLAMA_API_URL}/api/tags", timeout=1)
        data = resp.json()
        return [m["name"] for m in data.get("models", [])]
    except Exception:
        return []


@st.cache_data(ttl=15, show_spinner=False)
def _get_backend_status() -> dict:
    status = {
        "mode": "offline",
        "ok": False,
        "url": LUNA_API_URL,
        "backend": "luna-backend-api",
        "engine_available": bool(_IA_DISPONIBLE),
        "provider": LUNA_LLM_PROVIDER,
        "default_model": LUNA_LLM_MODEL,
        "state_text": "Sin backend HTTP disponible",
    }
    try:
        response = http_req.get(f"{LUNA_API_URL}/health", timeout=1.5)
        if response.ok:
            data = response.json()
            status.update(
                {
                    "mode": "api",
                    "ok": True,
                    "backend": data.get("backend") or "luna-backend-api",
                    "engine_available": bool(data.get("engine_available", False)),
                    "provider": data.get("provider") or LUNA_LLM_PROVIDER,
                    "default_model": data.get("default_model") or LUNA_LLM_MODEL,
                    "state_text": "Backend HTTP activo",
                }
            )
            return status
    except Exception:
        pass

    if _IA_DISPONIBLE:
        local_status = analysis_service.get_engine_status()
        status.update(
            {
                "mode": "local-fallback",
                "ok": True,
                "provider": local_status.get("provider") or status["provider"],
                "default_model": local_status.get("default_model") or status["default_model"],
                "engine_available": bool(local_status.get("available", status["engine_available"])),
                "state_text": "Modo local sin backend HTTP",
            }
        )
    return status


def _model_label(model_name: str) -> str:
    raw_name = (model_name or "").strip()
    display_name = raw_name[6:] if raw_name.startswith("llm2::") else raw_name
    lowered = display_name.lower()

    if lowered == "gpt-5-pro":
        base_label = "GPT-5 Pro"
    elif lowered == "gpt-5":
        base_label = "GPT-5"
    elif lowered == "gpt-5-mini":
        base_label = "GPT-5 Mini"
    elif lowered == "gpt-4o":
        base_label = "GPT-4o"
    elif lowered == "gpt-4o-mini":
        base_label = "GPT-4o Mini"
    elif lowered == "deepseek-chat":
        base_label = "DeepSeek Chat"
    elif lowered in {"deepseek-reasoner", "deepseek-r1"}:
        base_label = "DeepSeek Reasoner"
    else:
        base_label = display_name

    provider_label = "DeepSeek" if raw_name.startswith("llm2::") or "deepseek" in lowered else "OpenAI"
    return f"{base_label} ({provider_label})"
