import streamlit as st
import pandas as pd
import json
import io
import csv
from html import escape
from urllib.parse import quote

from luna.monitoring import merge_lan_computers_with_agents

from app.views.study_support import (
    build_pc_user_summary,
    build_user_pc_map,
    pc_access_key,
    user_access_key,
)

def table_to_csv_bytes(rows):
    rows = list(rows or [])
    if not rows:
        return b""
    fieldnames = []
    for row in rows:
        for key in row.keys():
            if key not in fieldnames:
                fieldnames.append(key)
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=fieldnames, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(rows)
    return buffer.getvalue().encode("utf-8-sig")


def render_csv_download(label, rows, filename, key):
    if not rows:
        return
    st.download_button(
        label,
        table_to_csv_bytes(rows),
        file_name=filename,
        mime="text/csv",
        key=key,
        use_container_width=True,
    )


def render_study_css():
    st.markdown(
        """
        <style>
            div[data-testid="stAppViewContainer"] .main .block-container {
                max-width: 1420px;
                padding-top: 1.1rem;
                padding-bottom: 2rem;
            }
            div[data-testid="stVerticalBlock"] {
                gap: 0.72rem;
            }
            div[data-testid="stHorizontalBlock"] {
                align-items: flex-start;
            }
            div[data-testid="stHeading"] h1 {
                font-size: 1.42rem;
                line-height: 1.15;
                margin: 0.1rem 0 0.28rem 0;
            }
            div[data-testid="stHeading"] h2 {
                font-size: 1.08rem;
                line-height: 1.2;
                margin: 0.08rem 0 0.2rem 0;
            }
            div[data-testid="stHeading"] h3,
            div[data-testid="stHeading"] h4 {
                font-size: 0.95rem;
                line-height: 1.18;
                margin: 0.05rem 0 0.15rem 0;
            }
            div[data-testid="stMetric"] {
                padding: 0.3rem 0.4rem;
            }
            div[data-testid="stMetricValue"] {
                font-size: 1rem;
                line-height: 1.15;
            }
            div[data-testid="stMetricLabel"] {
                font-size: 0.78rem;
            }
            div[data-testid="stVerticalBlockBorderWrapper"],
            div[data-testid="stAlert"] {
                border-radius: 8px;
            }
            .stButton button,
            div[data-testid="stDownloadButton"] button {
                min-height: 2.55rem;
                padding: 0.45rem 0.9rem;
                border-radius: 8px;
                font-family: Arial, "Segoe UI", sans-serif !important;
                font-size: 0.92rem;
                font-weight: 650;
            }
            div[data-testid="stButton"],
            div[data-testid="stDownloadButton"] {
                margin-top: 0 !important;
                margin-bottom: 0 !important;
            }
            div[data-testid="stButton"] > div,
            div[data-testid="stDownloadButton"] > div {
                margin-top: 0 !important;
                margin-bottom: 0 !important;
            }
            div[data-baseweb="input"] > div,
            div[data-baseweb="select"] > div,
            div[data-testid="stTextInputRootElement"] > div,
            div[data-testid="stTextArea"] textarea {
                border-radius: 8px;
            }
            .stTabs [data-baseweb="tab-list"] {
                gap: 0.25rem;
                border-bottom: 1px solid #263241;
            }
            .stTabs [data-baseweb="tab"] {
                height: 2.3rem;
                padding: 0.3rem 0.8rem;
                font-size: 0.9rem;
            }
            div[data-testid="stExpander"] details summary {
                min-height: 2.4rem;
                padding-top: 0.4rem;
                padding-bottom: 0.4rem;
            }
            div[data-testid="stFileUploader"] section {
                border-radius: 8px;
                border: 1px dashed #334155;
                background: rgba(15, 23, 42, 0.34);
            }
            .study-compact-title {
                margin: 0.02rem 0 0.18rem 0;
                color: #f8fafc;
                font-size: 1.06rem;
                font-weight: 760;
                line-height: 1.2;
            }
            .study-compact-caption {
                margin: 0 0 0.3rem 0;
                color: #94a3b8;
                font-size: 0.84rem;
                line-height: 1.25;
            }
            .analysis-shell {
                max-width: 1360px;
                width: 100%;
                margin: 0 auto;
            }
            .luna-breadcrumb {
                margin: 0.1rem 0 0.35rem 0;
                color: #9ca3af;
                font-size: 0.84rem;
                font-weight: 600;
                line-height: 1.25;
            }
            .luna-index-badge {
                display: inline-flex;
                align-items: center;
                justify-content: center;
                width: 2.25rem;
                min-height: 2.25rem;
                border: 1px solid rgba(148, 163, 184, 0.24);
                border-radius: 8px;
                color: #cbd5e1;
                font-size: 0.9rem;
                font-weight: 750;
                line-height: 1;
            }
            .luna-list-name {
                color: #f8fafc;
                font-size: 1rem;
                font-weight: 760;
                line-height: 1.15;
                margin-bottom: 0.16rem;
            }
            .luna-list-meta {
                color: #94a3b8;
                font-size: 0.8rem;
                line-height: 1.2;
            }
            .luna-stat-label {
                color: #94a3b8;
                font-size: 0.78rem;
                font-weight: 650;
                line-height: 1.1;
                margin-bottom: 0.14rem;
            }
            .luna-stat-value {
                color: #f8fafc;
                font-size: 0.94rem;
                font-weight: 720;
                line-height: 1.2;
            }
            .study-stat-strip {
                display: grid;
                grid-template-columns: repeat(auto-fit, minmax(8.5rem, 1fr));
                gap: 0.6rem;
                margin: 0.18rem 0 0.55rem 0;
            }
            .study-stat-item {
                border: 1px solid #263241;
                border-radius: 8px;
                padding: 0.55rem 0.7rem;
                background: rgba(15, 23, 42, 0.42);
            }
            .study-stat-label {
                color: #94a3b8;
                font-size: 0.76rem;
                font-weight: 650;
                line-height: 1.1;
            }
            .study-stat-value {
                margin-top: 0.14rem;
                color: #f8fafc;
                font-size: 0.95rem;
                font-weight: 760;
                line-height: 1.15;
                word-break: break-word;
            }
        </style>
        """,
        unsafe_allow_html=True,
    )


def render_analysis_css():
    st.markdown(
        """
        <style>
            div[data-testid="stAppViewContainer"] .main .block-container {
                max-width: 1420px;
                padding-top: 1.1rem;
                padding-bottom: 2rem;
            }
            div[data-testid="stVerticalBlock"] {
                gap: 0.72rem;
            }
            div[data-testid="stHeading"] h1 {
                font-size: 1.42rem;
                line-height: 1.15;
                margin: 0.1rem 0 0.28rem 0;
            }
            div[data-testid="stHeading"] h2 {
                font-size: 1.08rem;
                line-height: 1.2;
                margin: 0.08rem 0 0.2rem 0;
            }
            div[data-testid="stHeading"] h3,
            div[data-testid="stHeading"] h4 {
                font-size: 0.95rem;
                line-height: 1.18;
                margin: 0.05rem 0 0.15rem 0;
            }
            div[data-testid="stVerticalBlockBorderWrapper"],
            div[data-testid="stAlert"] {
                border-radius: 8px;
            }
            div[data-testid="stFileUploader"] section {
                border-radius: 8px;
                border: 1px dashed #334155;
                background: rgba(15, 23, 42, 0.34);
            }
            div[data-testid="stProgressBar"] > div > div {
                border-radius: 999px;
            }
            .stButton button,
            div[data-testid="stDownloadButton"] button {
                min-height: 2.55rem;
                padding: 0.45rem 0.9rem;
                border-radius: 8px;
                font-family: Arial, "Segoe UI", sans-serif !important;
                font-weight: 650;
                font-size: 0.92rem;
                white-space: nowrap;
            }
            div[data-testid="stButton"],
            div[data-testid="stDownloadButton"] {
                margin-top: 0 !important;
                margin-bottom: 0 !important;
            }
            div[data-testid="stButton"] > div,
            div[data-testid="stDownloadButton"] > div {
                margin-top: 0 !important;
                margin-bottom: 0 !important;
            }
            div[data-baseweb="input"] > div,
            div[data-baseweb="select"] > div,
            div[data-testid="stTextInputRootElement"] > div,
            div[data-testid="stTextArea"] textarea {
                border-radius: 8px;
            }
            div[data-testid="stHorizontalBlock"] {
                align-items: center;
            }
            .analysis-muted {
                color: #94a3b8;
                font-size: 0.8rem;
                line-height: 1.35;
            }
            .analysis-shell {
                max-width: 1360px;
                width: 100%;
                margin: 0 auto;
            }
            .luna-breadcrumb {
                margin: 0.1rem 0 0.35rem 0;
                color: #9ca3af;
                font-size: 0.84rem;
                font-weight: 600;
                line-height: 1.25;
            }
            .luna-index-badge {
                display: inline-flex;
                align-items: center;
                justify-content: center;
                width: 2.25rem;
                min-height: 2.25rem;
                border: 1px solid rgba(148, 163, 184, 0.24);
                border-radius: 8px;
                color: #cbd5e1;
                font-size: 0.9rem;
                font-weight: 750;
                line-height: 1;
            }
            .luna-list-name {
                color: #f8fafc;
                font-size: 1rem;
                font-weight: 760;
                line-height: 1.15;
                margin-bottom: 0.16rem;
            }
            .luna-list-meta {
                color: #94a3b8;
                font-size: 0.8rem;
                line-height: 1.2;
            }
            .luna-stat-label {
                color: #94a3b8;
                font-size: 0.78rem;
                font-weight: 650;
                line-height: 1.1;
                margin-bottom: 0.14rem;
            }
            .luna-stat-value {
                color: #f8fafc;
                font-size: 0.94rem;
                font-weight: 720;
                line-height: 1.2;
            }
            .luna-status-rail {
                display: flex;
                align-items: stretch;
                gap: 0.55rem;
                flex-wrap: wrap;
            }
            .luna-status-chip {
                min-width: 7.2rem;
                padding: 0.48rem 0.62rem;
                border: 1px solid rgba(148, 163, 184, 0.22);
                border-radius: 8px;
                background: rgba(15, 23, 42, 0.48);
            }
            .luna-status-chip.is-complete {
                border-color: rgba(34, 197, 94, 0.45);
                background: rgba(22, 101, 52, 0.16);
            }
            .luna-status-chip.is-partial,
            .luna-status-chip.is-running {
                border-color: rgba(56, 189, 248, 0.38);
                background: rgba(14, 116, 144, 0.14);
            }
            .luna-status-chip.is-pending {
                border-color: rgba(148, 163, 184, 0.22);
                background: rgba(15, 23, 42, 0.48);
            }
            .luna-status-chip.is-error {
                border-color: rgba(248, 113, 113, 0.45);
                background: rgba(127, 29, 29, 0.18);
            }
            .luna-status-chip-label {
                color: #94a3b8;
                font-size: 0.75rem;
                font-weight: 650;
                line-height: 1.05;
                margin-bottom: 0.12rem;
            }
            .luna-status-chip-value {
                color: #f8fafc;
                font-size: 0.96rem;
                font-weight: 760;
                line-height: 1.15;
                white-space: nowrap;
            }
        </style>
        """,
        unsafe_allow_html=True,
    )


def render_panel_title(title, caption=""):
    st.markdown(f'<div class="study-compact-title">{escape(str(title))}</div>', unsafe_allow_html=True)
    if caption:
        st.markdown(f'<div class="study-compact-caption">{escape(str(caption))}</div>', unsafe_allow_html=True)


def render_inline_index_badge(value):
    st.markdown(
        f'<div class="analysis-muted" style="font-weight:700;letter-spacing:0.02em;text-transform:uppercase;">Registro {escape(str(value))}</div>',
        unsafe_allow_html=True,
    )


def render_analysis_shell_start():
    st.markdown('<div class="analysis-shell">', unsafe_allow_html=True)


def render_analysis_shell_end():
    st.markdown('</div>', unsafe_allow_html=True)


def render_study_stat_strip(items):
    items = list(items or [])
    if not items:
        return

    row_size = min(3, len(items))
    for start in range(0, len(items), row_size):
        row_items = items[start : start + row_size]
        cols = st.columns(len(row_items))
        for col, (label, value) in zip(cols, row_items):
            with col:
                with st.container(border=True):
                    st.caption(str(label))
                    st.markdown(f"**{str(value)}**")


def render_study_path(parts):
    return


def render_data_stage(current_stage, pc_name="", user_name=""):
    return


def build_study_route_href(level, pc_key="", user_key="", share_ip="", share_root=""):
    params = []
    session_token = str(st.query_params.get("t", "") or "").strip()
    if session_token:
        params.append(("t", session_token))
    params.append(("app_section", "Estudio"))
    params.append(("study_level", level))
    if pc_key:
        params.append(("study_pc_key", pc_key))
    if user_key:
        params.append(("study_user_key", user_key))
    if share_ip:
        params.append(("study_share_ip", share_ip))
    if share_root:
        params.append(("study_share_root", share_root))
    return "?" + "&".join(f"{quote(str(key))}={quote(str(value))}" for key, value in params)


def apply_study_route_query_params():
    level = st.query_params.get("study_level", "")
    if level not in {"redlocal", "pcs", "compartidos", "usuarios", "detalle", "extraccion"}:
        return
    pc_key = st.query_params.get("study_pc_key", "")
    user_key = st.query_params.get("study_user_key", "")
    share_ip = st.query_params.get("study_share_ip", "")
    share_root = st.query_params.get("study_share_root", "")
    if level in {"usuarios", "detalle", "extraccion"} and not pc_key:
        level = "pcs"
        user_key = ""
    if level in {"detalle", "extraccion"} and not user_key:
        level = "usuarios"
    if level == "compartidos":
        st.session_state.selected_share_ip = share_ip
        st.session_state.selected_share_root = share_root if share_ip else ""
    else:
        st.session_state.selected_share_ip = ""
        st.session_state.selected_share_root = ""
    set_data_level(
        level,
        pc_key=pc_key,
        user_key=user_key,
    )


def split_pc_access_key(pc_key):
    ip_address, _, pc_name = str(pc_key or "").partition("|")
    return ip_address.strip(), pc_name.strip()


def split_user_access_key(user_key):
    parts = str(user_key or "").split("|")
    while len(parts) < 4:
        parts.append("")
    return parts[0].strip(), parts[1].strip(), parts[2].strip(), parts[3].strip()


def share_route_name(root_path):
    root_text = str(root_path or "").strip()
    parts = [part for part in root_text.split("\\") if part]
    if len(parts) >= 2:
        return parts[1]
    return Path(root_text).name if root_text else "Compartido"


def render_study_level_route(current_level, pc_name="", user_name="", pc_key="", user_key=""):
    pc_key = pc_key or st.session_state.get("focused_pc_map_key", "")
    user_key = user_key or st.session_state.get("focused_user_map_key", "")
    route = [
        ("RedLocal", "redlocal", "", "", "", ""),
    ]
    if current_level in {"pcs", "usuarios", "detalle", "extraccion"}:
        route.append(("Computadoras", "pcs", "", "", "", ""))
    if current_level == "compartidos":
        selected_share_ip = st.session_state.get("selected_share_ip", "")
        selected_share_root = st.session_state.get("selected_share_root", "")
        route.append(("Compartidos", "compartidos", "", "", "", ""))
        if selected_share_ip:
            route.append((selected_share_ip, "compartidos", "", "", selected_share_ip, ""))
        if selected_share_ip and selected_share_root:
            route.append((share_route_name(selected_share_root), "compartidos", "", "", selected_share_ip, selected_share_root))
    if current_level in {"usuarios", "detalle", "extraccion"} and pc_key:
        route.append((pc_name or "PC seleccionada", "usuarios", pc_key, "", "", ""))
    if current_level in {"detalle", "extraccion"} and pc_key and user_key:
        route.append((user_name or "Usuario seleccionado", "detalle", pc_key, user_key, "", ""))
    if current_level == "extraccion" and pc_key and user_key:
        route.append(("Extraccion", "extraccion", pc_key, user_key, "", ""))
    route_html = '<span class="study-route-sep">/</span>'.join(
        (
            f'<a class="study-route-item study-route-link" target="_self" '
            f'href="{escape(build_study_route_href(level, item_pc_key, item_user_key, item_share_ip, item_share_root), quote=True)}">'
            f'{escape(str(label))}</a>'
        )
        for label, level, item_pc_key, item_user_key, item_share_ip, item_share_root in route
        if label
    )
    st.markdown(
        """
        <style>
            .study-route-strip {
                display: flex;
                align-items: center;
                min-height: 1.65rem;
                margin: 0.15rem 0 0.45rem 0;
                padding: 0.25rem 0.65rem;
                border: 1px solid #1f7a4c;
                border-left: 5px solid #22c55e;
                border-radius: 6px;
                background: rgba(34, 197, 94, 0.08);
                color: #d7fbe4;
            }
            .study-route-items {
                display: flex;
                align-items: center;
                flex-wrap: wrap;
                gap: 0.35rem;
                font-weight: 650;
                font-size: 0.86rem;
            }
            .study-route-sep {
                color: #6b7280;
                font-weight: 700;
            }
            .study-route-item {
                color: #38bdf8;
            }
            .study-route-link {
                text-decoration: none !important;
                padding: 0.08rem 0.18rem;
                border-radius: 4px;
            }
            .study-route-link:hover {
                background: rgba(34, 197, 94, 0.18);
                color: #ffffff;
            }
        </style>
        <div class="study-route-strip">
            <span class="study-route-items">""" + route_html + """</span>
        </div>
        """,
        unsafe_allow_html=True,
    )


def get_study_level_context(current_level, agents, activity):
    if current_level not in {"usuarios", "detalle", "extraccion"}:
        return "", "", "", ""
    merged_lan = merge_lan_computers_with_agents(st.session_state.get("lan_computers", []), agents)
    user_map_rows = build_user_pc_map(merged_lan, activity)
    pc_summary_rows = build_pc_user_summary(merged_lan, user_map_rows)
    focused_pc = next(
        (row for row in pc_summary_rows if pc_access_key(row) == st.session_state.get("focused_pc_map_key", "")),
        None,
    )
    focused_user = next(
        (row for row in user_map_rows if user_access_key(row) == st.session_state.get("focused_user_map_key", "")),
        None,
    )
    pc_name = ""
    if focused_pc:
        pc_name = focused_pc.get("pc") or focused_pc.get("ip") or ""
    elif focused_user:
        pc_name = focused_user.get("pc") or focused_user.get("ip") or ""
    elif st.session_state.get("focused_pc_map_key"):
        fallback_ip, fallback_pc = split_pc_access_key(st.session_state.get("focused_pc_map_key", ""))
        pc_name = fallback_pc or fallback_ip
    user_name = focused_user.get("usuario") if focused_user else ""
    if not user_name and st.session_state.get("focused_user_map_key"):
        _, _, fallback_user, _ = split_user_access_key(st.session_state.get("focused_user_map_key", ""))
        user_name = fallback_user
    return (
        pc_name,
        user_name,
        pc_access_key(focused_pc) if focused_pc else st.session_state.get("focused_pc_map_key", ""),
        user_access_key(focused_user) if focused_user else st.session_state.get("focused_user_map_key", ""),
    )


def set_data_level(level, pc_key="", user_key=""):
    st.session_state.data_level = level
    st.session_state.focused_pc_map_key = pc_key or ""
    st.session_state.focused_user_map_key = user_key or ""
    if not user_key:
        st.session_state.selected_user_map_key = ""


def get_data_level():
    level = st.session_state.get("data_level", "redlocal")
    if not st.session_state.get("focused_pc_map_key") and level in {"usuarios", "detalle", "extraccion"}:
        return "pcs"
    if not st.session_state.get("focused_user_map_key") and level in {"detalle", "extraccion"}:
        return "usuarios"
    return level


def clear_pc_master_filters():
    st.session_state.pc_master_search = ""
    st.session_state.pc_master_agent_filter = "Todos"
    st.session_state.pc_master_user_filter = "Todos"


def clear_share_root_filters():
    st.session_state.share_root_search = ""
    st.session_state.share_root_state_filter = "Todos"
    st.session_state.share_root_origin_filter = "Todos"
    st.session_state.selected_share_ip = ""
    st.session_state.selected_share_root = ""


def user_detail_url(row):
    params = {
        "view": "user_detail",
        "ip": row.get("ip") or "",
        "pc": row.get("pc") or "",
        "user": row.get("usuario") or "",
    }
    return "?" + "&".join(f"{key}={quote(str(value))}" for key, value in params.items())


def selected_user_activity_rows(activity, selected_user):
    selected_pc = user_compare_key(selected_user.get("pc"))
    selected_user_name = user_compare_key(selected_user.get("usuario"))
    rows = []
    for event in activity or []:
        if user_compare_key(event.get("equipo")) != selected_pc:
            continue
        if user_compare_key(event.get("usuario_pc")) != selected_user_name:
            continue
        rows.append(
            {
                "hora": format_admin_timestamp(event.get("event_at")),
                "accion": event.get("accion") or "",
                "proyecto": event.get("proyecto") or "",
                "archivo": Path(event.get("ruta_archivo", "")).name if event.get("ruta_archivo") else "",
                "extension": event.get("extension") or "",
                "ruta": event.get("ruta_archivo") or "",
            }
        )
    return rows


def normalize_user_file_rows(work_rows, current_content_rows):
    files = []
    seen = set()
    for row in work_rows or []:
        route = row.get("ruta") or ""
        key = route.lower() or f"event:{row.get('hora')}:{row.get('archivo')}"
        if key in seen:
            continue
        seen.add(key)
        files.append(
            {
                "origen": "cambio detectado",
                "archivo": row.get("archivo") or "",
                "proyecto": row.get("proyecto") or "",
                "extension": row.get("extension") or "",
                "ruta": route,
                "fecha": row.get("hora") or "",
                "accion": row.get("accion") or "",
                "tamano_bytes": "",
            }
        )

    for row in current_content_rows or []:
        route = row.get("ruta") or ""
        key = route.lower() or f"file:{row.get('archivo')}:{row.get('modificado')}"
        if key in seen:
            continue
        seen.add(key)
        files.append(
            {
                "origen": "contenido actual",
                "archivo": row.get("archivo") or "",
                "proyecto": row.get("proyecto") or "",
                "extension": row.get("extension") or "",
                "ruta": route,
                "fecha": row.get("modificado") or "",
                "accion": "",
                "tamano_bytes": row.get("tamano_bytes") or "",
            }
        )
    return files
